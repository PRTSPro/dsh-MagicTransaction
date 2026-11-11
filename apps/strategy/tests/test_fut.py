# -*- coding: utf-8 -*-
r"""期货域策略层测试（2026-10-13）：源判定 / universe 语法 / 域目录 / 装配口径 / 守卫 / 引擎路由。

跑法：%PY% E:\A-data\apps\strategy\tests\test_fut.py
依赖 ducklake_fut / 引擎 exe 的用例在缺依赖时**判 FAIL（rc=1）**，不静默 SKIP
（2026-10-21 D2，同 test_ashare_xcheck 口径；确无该环境须显式 `ADATA_XCHECK_SKIP=1` 才降级）。

🔴 本套件里最要紧的三条（都是"静默错"的典型，全部由 2026-10-13 的实测事故转成钉子）：
  1. **市场路由**：期货 bars 必须走 `--market fut` 且 **`perf.annual_days=244`**（不是加密的 365）
     —— 路由错了不会报错，只是数字全错（参考实现曾把全 A 股篮子路由到加密引擎）。
  2. **`trading_day` 必须是 8 位 `YYYYMMDD`**：装配器一度直接 `CAST(DATE AS VARCHAR)`
     ⇒ 给带横杠的 ISO ⇒ 引擎 equity 键与全项目 `d8` 惯例不一致（错一天就前视一天那类）。
  3. **真实合约的 `in_universe` 覆盖守卫**：`fut_main` 只有单日快照 ⇒ 覆盖不到的日子恒 false
     ⇒ 开仓次日就换月平仓、策略一天都没持有，而结构性判据全绿。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, r"E:\A-data\apps")
# ⚠️ **独立跑时必须显式设编码**：本机控制台是 GBK，文案里的 `⇒`/`✓` 会直接
# `UnicodeEncodeError` 崩掉整套（在 `run_all.py` 下不炸是因为总入口重设了编码
# ⇒ 只有"独立跑"这一条路径会中招，最容易漏）。
for _x in (sys.stdout, sys.stderr):
    _x.reconfigure(encoding="utf-8", errors="replace")

import duckdb  # noqa: E402

from strategy import loader  # noqa: E402
from strategy.errors import BadArgs  # noqa: E402
from strategy.sources import (  # noqa: E402
    FUT_FREQS,
    fut_freq,
    is_fut_spec,
    materialize_bars_fut,
    spec_gaps,
)
from strategy.universe import fut_symbols_of, validate_universe  # noqa: E402

PASS = FAIL = 0
FUT_CATALOG = Path(r"E:\A-data\ducklake_fut\catalog.db")
EXE = Path(r"E:\A-data\scripts\md_tools\target\release\strategy.exe")
TMP = Path(r"E:\A-data\工作区\期货域_20261013\_test_fut_out")
CONT = "TA0.CZCE"          # 连续码（有 5m 数据）；两档手续费不同（平今 0 / 平昨 3.0）


def ok(desc: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {desc}")
    else:
        FAIL += 1
        print(f"  [FAIL] {desc}  {detail}")


def expect_bad(desc: str, fn, needle: str) -> None:
    try:
        fn()
    except BadArgs as e:
        ok(desc, needle in str(e), f"文案里没有 {needle!r}：{str(e)[:160]}")
    except Exception as e:                      # noqa: BLE001
        ok(desc, False, f"抛了非 BadArgs：{type(e).__name__}: {e}")
    else:
        ok(desc, False, "没有报错（应当 fail-closed）")


def _depfail(msg: str) -> int:
    """依赖缺失 = 判据**未执行**（2026-10-21 D2：同 test_ashare_xcheck/test_crypto_xcheck 口径）。

    修复前：打印 `SKIP` + `结果：PASS=… FAIL=0` + **rc=0** ⇒ `run_all.py` 记成"通过"、
    门禁「策略层测试」也绿，而 §4~§6（**装配口径 / 三道守卫 / 引擎路由** —— 本套件里
    最要紧的三条）根本没跑。现口径：默认 **rc=1**（缺依赖就是失败）；确实没有该环境的
    机器须**显式**置 `ADATA_XCHECK_SKIP=1` 才降级为 SKIP(rc=0) —— 把"没验"变成一次有意选择。
    """
    if os.environ.get("ADATA_XCHECK_SKIP") == "1":
        print(f"SKIP（ADATA_XCHECK_SKIP=1 显式降级）：{msg}")
        print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=1")
        return 0
    print(f"FAIL：{msg}")
    print("  这是**判据未执行**，不是通过 —— 修依赖，或显式置 ADATA_XCHECK_SKIP=1")
    print(f"\n结果：PASS={PASS} FAIL={FAIL + 1} SKIP=0")
    return 1


def _strat(universe, period=("20260914", "20260918")):
    return SimpleNamespace(config={"universe": list(universe), "period": list(period)})


print("== 1. 源判定与 freq 解析 ==")
for s in ("fut", "fut:1d", "FUT:5M", " fut "):
    ok(f"is_fut_spec({s!r})", is_fut_spec(s))
for s in ("crypto:1d", "lake", "etf", "futures", "", None, 123):
    ok(f"非期货源 {s!r}", not is_fut_spec(s))
ok("缺省 freq = 1d", fut_freq("fut") == "1d")
ok("显式 freq", fut_freq("fut:60m") == "60m")
ok("freq 白名单", set(FUT_FREQS) == {"1m", "5m", "15m", "30m", "60m", "1d"})
expect_bad("非法 freq 报错", lambda: fut_freq("fut:3m"), "不支持")

print("== 2. universe 语法与域目录 ==")
ok("fut_symbols_of 提取两项",
   fut_symbols_of(["fut:MA2701.CZCE,RB0.SHFE"]) == ["MA2701.CZCE", "RB0.SHFE"])
ok("validate_universe 接受 fut: 项", validate_universe(["fut:MA0.CZCE"]) == ["fut:MA0.CZCE"])
ok("loader 域目录含 fut", "fut" in loader.DOMAIN_DIRS)
ok("universe 推断域 = fut", loader._domain_of_universe(["fut:MA0.CZCE"]) == "fut")
ok("crypto: 仍推断为 crypto", loader._domain_of_universe(["crypto:BTCUSDT"]) == "crypto")
expect_bad("fut: 乱码报错", lambda: validate_universe(["fut:乱码"]), "语法非法")

print("== 3. 三域不混跑（fail-closed）==")
# 守卫在 `pipeline.py` 的 fut 分支里（装配器只看 `fut:` 项，不看其它项）。这里用**源码钉子**：
# 守卫被删/改文案就会红 —— 比"跑一遍全管线"更稳（后者依赖策略文件契约，易受无关改动影响）。
_pipe = Path(r"E:\A-data\apps\strategy\pipeline.py").read_text(encoding="utf-8")
ok("pipeline 有 fut 混跑守卫", "混了两个市场：期货项" in _pipe)
ok("pipeline 有 fut 的 freq 一致性守卫", 'bars="fut:{_ff}" 要求' in _pipe)

if not (FUT_CATALOG.exists() and EXE.exists()):
    # 2026-10-21（D2）：原为 `== 4~6. SKIP（缺 …）==` + `sys.exit(1 if FAIL else 0)`
    # ⇒ 语法段全绿时 rc=0，而"装配口径 / 三道守卫 / 引擎路由"三条**整段消失**仍显示通过。
    _miss = FUT_CATALOG if not FUT_CATALOG.exists() else EXE
    sys.exit(_depfail(
        f"缺 {_miss} —— §4~6（装配口径 / 真实合约覆盖守卫 / 引擎路由）整段无法执行；"
        f"期货库缺失先跑期货日更（`md_tools 期货…`/`scripts\\v2\\落地\\期货日更.py`），"
        f"exe 缺失先 `python scripts\\md_tools\\build.py build --release`"))

print("== 4. 装配口径（真库）==")
TMP.mkdir(parents=True, exist_ok=True)
bars, meta = materialize_bars_fut(_strat([f"fut:{CONT}"]), TMP, freq="5m")
con = duckdb.connect()
cols = [c[0] for c in con.execute(
    f"DESCRIBE SELECT * FROM read_parquet('{Path(bars).as_posix()}')").fetchall()]
ok("bars 列齐备", all(c in cols for c in
   ("ts_code", "time", "trading_day", "d8", "open", "close", "raw_close", "adj_factor",
    "vol", "in_universe")), cols)
td = con.execute(f"SELECT DISTINCT trading_day FROM read_parquet('{Path(bars).as_posix()}')"
                 ).fetchall()
ok("trading_day 是 8 位 YYYYMMDD（带横杠会红）",
   all(len(r[0]) == 8 and r[0].isdigit() for r in td), td[:3])
ok("连续码 in_universe 恒 True",
   con.execute(f"SELECT count(*) FROM read_parquet('{Path(bars).as_posix()}') "
               f"WHERE NOT in_universe").fetchone()[0] == 0)
ok("adj_factor 恒 1.0（无复权）",
   con.execute(f"SELECT count(*) FROM read_parquet('{Path(bars).as_posix()}') "
               f"WHERE adj_factor <> 1.0").fetchone()[0] == 0)
ok("specs 已导出且非空", bool(meta.get("specs")) and meta.get("spec_rows", 0) > 0, meta.get("specs"))
ok("meta.market = fut 且 calendar 标记", meta["market"] == "fut" and meta["adjust"] == "none")

print("== 5. 守卫：真实合约 in_universe 覆盖 / 规格缺失 ==")
# 🔴 **"失败不污染他人产物"钉子**（2026-10-13）：装配器先落 bars/specs 再做守卫校验，
# 原先固定文件名 ⇒ 失败的那次会**覆盖**另一个 universe 已装配好的 specs（实测 CS 的失败
# 装配让引擎报出完全误导人的错误）。现在产物名带请求指纹 ⇒ 别人的文件必须**逐字节不变**。
import hashlib as _hl  # noqa: E402
_good_sha = _hl.sha256(Path(meta["specs"]).read_bytes()).hexdigest()
_good_bars_sha = _hl.sha256(Path(bars).read_bytes()).hexdigest()
_n_pq_before = len(list((TMP / "inputs").glob("*.parquet")))  # 半成品判据基线（成功装配后的产物数）
# ⚠️ **必须数 `inputs/` 这一层**：装配器把 bars/specs 写进 `<out_dir>\inputs\`
# ⇒ 数 `TMP/*.parquet` 会把判据变成**空跑**（永远 1 个 decisions.parquet ⇒ 恒绿）。
# 这是 2026-10-13 接续轮**自证能红时当场抓到**的构造错误（第一版就是这么写的）。
# ⚠️ **守卫用例必须落在与成功产物同一个目录**（2026-10-13 自我纠正）：
# 首版把它们放进独立目录 `TMP/guards` ⇒ 那样"污染"根本不可能发生，两条哈希断言
# **在固定文件名下也会绿** = **不是能变红的判据**（判据的构造必须让被测缺陷有机会显形）。
# 现在：成功装配 → 在同一目录触发失败装配 → 断言成功那份逐字节不变。
TMP2 = TMP
TMP2.mkdir(parents=True, exist_ok=True)
expect_bad("真实合约缺 fut_main 覆盖 ⇒ 拒",
           lambda: materialize_bars_fut(_strat(["fut:MA2701.CZCE"]), TMP2, freq="5m"),
           "fut_main")
expect_bad("缺参数的品种（CS）⇒ 拒",
           lambda: materialize_bars_fut(_strat(["fut:CS0.DCE"]), TMP2, freq="5m"), "参数缺失")
expect_bad("空标的 ⇒ 拒", lambda: materialize_bars_fut(_strat([]), TMP2, freq="5m"), "显式声明标的")
ok("失败装配不污染他人 specs（内容哈希不变）",
   _hl.sha256(Path(meta["specs"]).read_bytes()).hexdigest() == _good_sha)
ok("失败装配不污染他人 bars（内容哈希不变）",
   _hl.sha256(Path(bars).read_bytes()).hexdigest() == _good_bars_sha)
# 🔴 **半成品钉子**（2026-10-13 接续轮根治）：守卫失败必须**什么都不留下** —— 产物先写
# `<名字>.parquet.tmp`，守卫全过才 `os.replace` 提升为正式名，失败即删临时文件。两条判据：
# ① 目录里不出现该失败请求的 `.parquet`（不当"缺参数的假产品"留给下游）；
# ② 不残留 `.parquet.tmp`（不把垃圾留在 inputs 里）。
# **旧实现会让这两条判红**：直接 COPY 到正式名 ⇒ CS 那次会留下
# `bars.fut.5m.<它自己的 tag>.parquet` + `specs.fut.<tag>.parquet` 两份半成品，
# 且此刻正式名已经存在 ⇒ 数量 +2。（能红已实测，见轮次记录。）
_pq_now = sorted(p.name for p in (TMP / "inputs").glob("*.parquet"))
ok("失败装配不留半成品（.parquet 数量不增）", len(_pq_now) == _n_pq_before, _pq_now)
ok("失败装配不残留 .parquet.tmp", list((TMP / "inputs").glob("*.parquet.tmp")) == [],
   [p.name for p in (TMP / "inputs").glob("*.parquet.tmp")])

print("== 6. 引擎路由（真 exe）==")
day1 = [r[0] for r in con.execute(
    f"SELECT CAST(time AS VARCHAR) FROM read_parquet('{Path(bars).as_posix()}') "
    f"ORDER BY time LIMIT 4").fetchall()]
c2 = duckdb.connect()
c2.execute(f"""CREATE TABLE d AS SELECT * FROM (VALUES
    ('{CONT}','{day1[0]}','buy',1,NULL,false,0),
    ('{CONT}','{day1[2]}','sell',1,NULL,false,1)
) AS v(ts_code,time,action,qty,frac,reduce_only,step)""")
dec = TMP / "decisions.parquet"
dec.unlink(missing_ok=True)
c2.execute(f"COPY d TO '{dec.as_posix()}' (FORMAT PARQUET)")
r = subprocess.run([str(EXE), "backtest", "--market", "fut", "--bars", bars,
                    "--decisions", str(dec), "--specs", meta["specs"],
                    "--capital", "100000", "--json"],
                   capture_output=True, text=True, encoding="utf-8", errors="replace")
out = json.loads(r.stdout)
out = out.get("data", out)
ok("引擎跑通", out.get("ok") is not False and "stats" in out, str(out)[:160])
ok("路由 = fut（不是 crypto）", out["config"]["market"] == "fut", out["config"])
ok("年化天数 = 244（加密是 365 ⇒ 路由钉子）", out["perf"]["annual_days"] == 244.0)
ok("fut 摘要存在且带 unmodeled", "fut" in out and "unmodeled" in out["fut"])
ok("stats 拆 decisions/holds", "holds" in out["stats"] and out["stats"]["decisions"] >= 1,
   out["stats"])
ok("权益行是 5 列（交易日级）", all(len(e) == 5 for e in out["equity"]), out["equity"][:1])
tr = {t["action"]: t for t in out["trades"]}
ok("平今两档生效（TA 平今 0 / 平昨 3.0）",
   abs(tr["close"]["fee"] - 0.0) < 1e-9 and tr["close"]["close_today"] is True,
   f"fee={tr['close']['fee']} close_today={tr['close']['close_today']}")

# ---------------------------------------------------------------------------
# 状态三件套（`--emit-state`，2026-10-13 接续轮）：引擎直调 + **Python CLI 转发**两条路都要能落盘
# ---------------------------------------------------------------------------
# 为什么钉它：`--market fut` 此前**接受 `--emit-state` 却什么都不写**（静默忽略、rc=0）——
# 与加密域「两域旗标静默互串」同类（旗标被吞=结论变了却无任何信号）。现在必须"要么真写、
# 要么报错"。判据不止"文件在不在"：**恒等式 Σ浮盈 = 权益−现金** 逐日成立才是真落对了。
ST = TMP / "state"
# 🔴 **先清空目录**（2026-10-13 自证时抓到的假绿）：初版没清，`--emit-state` 被吞掉时
# 断言读的是**上一轮留下的文件** ⇒ 判据恒绿。任何"文件是否落盘"的判据都必须先删旧产物
# （同族坑见 .agents\docs\已知陷阱.md：陈旧产物让判据失效）。
import shutil as _sh                                      # noqa: E402
for _d in (ST, TMP / "state_cli", TMP / "cli_run"):
    _sh.rmtree(_d, ignore_errors=True)
ST.mkdir(parents=True, exist_ok=True)
r2 = subprocess.run([str(EXE), "backtest", "--market", "fut", "--bars", bars,
                     "--decisions", str(dec), "--specs", meta["specs"],
                     "--capital", "100000", "--emit-state", str(ST), "--json"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace")
out2 = json.loads(r2.stdout) if r2.stdout.strip().startswith("{") else {}
out2 = out2.get("data", out2)
st = out2.get("state")
ok("--emit-state 回显计数（不再静默忽略）",
   isinstance(st, dict) and st.get("trades") == len(out2.get("trades", [])), str(st))
files = {p.name for p in ST.glob("*.parquet")}
ok("三件套落盘（trades/positions/equity）",
   files == {"trades.parquet", "positions.parquet", "equity.parquet"}, sorted(files))
if files == {"trades.parquet", "positions.parquet", "equity.parquet"}:
    c3 = duckdb.connect()
    sp = ST.as_posix()
    n_tr = c3.execute(f"SELECT count(*) FROM read_parquet('{sp}/trades.parquet')").fetchone()[0]
    ok("trades 行数 = 引擎成交数", n_tr == len(out2.get("trades", [])),
       f"{n_tr} vs {len(out2.get('trades', []))}")
    n_dup = c3.execute(f"""SELECT count(*) FROM (SELECT trading_day, symbol
        FROM read_parquet('{sp}/positions.parquet') GROUP BY 1,2 HAVING count(*)>1)""").fetchone()[0]
    ok("positions 唯一键 (trading_day, symbol)", n_dup == 0, f"重复组 {n_dup}")
    # 🔴 两条独立路径算出来的数必须一致：快照的浮盈之和 == 权益 − 现金
    n_bad = c3.execute(f"""
        WITH p AS (SELECT trading_day, sum(unrealized) u
                   FROM read_parquet('{sp}/positions.parquet') GROUP BY 1)
        SELECT count(*) FROM p JOIN read_parquet('{sp}/equity.parquet') e USING(trading_day)
        WHERE abs(p.u - (e.equity - e.cash)) > 1e-6""").fetchone()[0]
    ok("恒等式 Σ浮盈 = 权益−现金（逐日）", n_bad == 0, f"破式 {n_bad} 日")
    cols_p = [r[0] for r in c3.execute(
        f"DESCRIBE SELECT * FROM read_parquet('{sp}/positions.parquet')").fetchall()]
    ok("positions 列契约（交易日/时刻/手数/方向/今仓/保证金）",
       cols_p == ["trading_day", "time", "symbol", "side", "lots", "lots_today", "entry_price",
                  "entry_trading_day", "mark_price", "margin", "unrealized"], str(cols_p))

# Python CLI 转发（三域共用：`crypto_extra` 在数据源分派之前组装）—— 窄窗口 1d，快且确定
ST2 = TMP / "state_cli"
cli = subprocess.run([sys.executable, "-m", "strategy", "backtest",
                      "--strategy", r"strategy\examples\fut\fut_trend_ma.py",
                      "--bars", "fut:1d", "--start", "20261001", "--end", "20261013",
                      "--capital", "10000", "--emit-state", str(ST2), "--json",
                      "--out-dir", str(TMP / "cli_run"), "--no-report"],
                     capture_output=True, text=True, encoding="utf-8", errors="replace",
                     cwd=r"E:\A-data\apps")
ok("CLI 接受 --emit-state 且 rc=0", cli.returncode == 0, cli.stderr[-200:])
ok("CLI 转发后三件套落盘（不是静默吞旗标）",
   (ST2 / "positions.parquet").exists() and (ST2 / "equity.parquet").exists(),
   sorted(p.name for p in ST2.glob("*.parquet")))

# ---------------------------------------------------------------------------
# == 7. manage 两遍路径（`managed_fut`，2026-10-13 接续轮）==
# ---------------------------------------------------------------------------
# 判据不止"能跑"：① 决策时刻必须**带时钟**（期货收市时刻随品种/日夜盘变化 ⇒ 纯日期
# 决策会被挪到错误时刻；管线对此 fail-closed）；② manage 决策必须**真的产生成交**
# （决策对不上 bar 时引擎**不报错**、只是永不成交 —— 本域最贵的静默失败）。
import shutil as _sh2                                        # noqa: E402
_MRUN = TMP / "manage_run"
_sh2.rmtree(_MRUN, ignore_errors=True)
cli2 = subprocess.run([sys.executable, "-m", "strategy", "backtest",
                       "--strategy", r"strategy\examples\fut\fut_manage_demo.py",
                       "--bars", "fut:1d", "--start", "20260601", "--end", "20261013",
                       "--capital", "10000", "--json",
                       "--out-dir", str(_MRUN), "--no-report"],
                      capture_output=True, text=True, encoding="utf-8", errors="replace",
                      cwd=r"E:\A-data\apps")
ok("期货 manage 两遍路径 rc=0", cli2.returncode == 0, cli2.stderr[-200:])
_j2 = json.loads(cli2.stdout) if cli2.stdout.strip().startswith("{") else {}
_d2 = _j2.get("data", _j2)
_mg = _d2.get("manage") or {}
ok("manage 有事件与决策（两遍路径真的跑了）",
   int(_mg.get("events") or 0) > 0 and int(_mg.get("decisions") or 0) > 0, str(_mg)[:160])
_dfiles = list(_MRUN.rglob("decisions_final.parquet"))
ok("决策文件落盘", bool(_dfiles), str(_MRUN))
if _dfiles:
    _c = duckdb.connect()
    _p = _dfiles[-1].as_posix()
    _n_clock = _c.execute(f"SELECT count(*) FROM read_parquet('{_p}') "
                          f"WHERE strpos(CAST(time AS VARCHAR),' ')>0").fetchone()[0]
    _n_all = _c.execute(f"SELECT count(*) FROM read_parquet('{_p}')").fetchone()[0]
    ok("全部决策时刻都带时钟（期货没有固定 offset 可用）", _n_clock == _n_all,
       f"{_n_clock}/{_n_all}")
    _mgr_t = {r[0] for r in _c.execute(
        f"""SELECT DISTINCT CAST(time AS VARCHAR) FROM read_parquet('{_p}')
            WHERE note IS NOT NULL AND note <> '' AND note NOT LIKE 'sig:%'""").fetchall()}
    ok("manage 类决策进了决策文件", len(_mgr_t) > 0, f"{len(_mgr_t)} 个时刻")
    # 🔴 **拿决策文件重跑引擎**，证 manage 决策真的成交（对不上 bar 时不会报错、只会 0 成交）
    _bars = sorted(_MRUN.rglob("bars.fut.*.parquet"))
    _specs = sorted(_MRUN.rglob("specs.fut.*.parquet"))
    if _bars and _specs and _mgr_t:
        _r3 = subprocess.run([str(EXE), "backtest", "--market", "fut", "--bars", str(_bars[-1]),
                              "--decisions", str(_dfiles[-1]), "--specs", str(_specs[-1]),
                              "--capital", "10000", "--json"],
                             capture_output=True, text=True, encoding="utf-8", errors="replace")
        _o3 = json.loads(_r3.stdout) if _r3.stdout.strip().startswith("{") else {}
        _o3 = _o3.get("data", _o3)
        _hit = [t for t in (_o3.get("trades") or []) if t.get("decision_time") in _mgr_t]
        ok("manage 决策**真的产生成交**（不是静默丢弃）", len(_hit) > 0,
           f"命中 {len(_hit)}/{len(_o3.get('trades') or [])} 笔")
        # 成交错位口径：决策在 D 日 → 成交在**下一交易日**（1d 下 D 的 bar 时刻 = 00:00）
        _later = [t for t in _hit if str(t.get("trading_day")) > str(t.get("decision_time"))[:10].replace("-", "")]
        ok("成交落在决策日之后（next_open 口径）", len(_later) == len(_hit),
           f"{len(_later)}/{len(_hit)}")

# ---------------------------------------------------------------------------
# == 8. 规格**缺项判据**（`sources._SPEC_GAP_SQL`，2026-10-13 接续轮）==
# ---------------------------------------------------------------------------
# 为什么单列：装配器守卫**曾经只覆盖 `by_lot`** ⇒ `by_amount` + 费率全 NULL（**真库 RB 的现状，
# 全库唯一**）能**过守卫**，一路走到引擎深处才炸——实测报的是 duckdb 底层错误
# `Invalid column type Null at index: 4, name: CAST(fee_open AS "DOUBLE")` + **rc=3（内部错误）**，
# 指不出"去补 fut_variety 的费率"（报错指向错方向比没报错更坏）。
# 判据用**同一段 SQL**（正本）在合成规格表上跑，避免与守卫两处漂移。
import tempfile as _tf                                          # noqa: E402
_SP = Path(_tf.mkdtemp()) / "specs_gap.parquet"
_c5 = duckdb.connect()
_c5.execute("CREATE TABLE s(symbol VARCHAR, multiplier DOUBLE, price_tick DOUBLE, "
            "margin_rate DOUBLE, fee_open DOUBLE, fee_close DOUBLE, "
            "fee_close_today DOUBLE, fee_mode VARCHAR)")
_c5.execute("""INSERT INTO s VALUES
    ('A.X',10.0,1.0,0.10,NULL,NULL,NULL,'by_amount'),
    ('B.X',10.0,1.0,0.10,1.0,1.0,NULL,'by_lot'),
    ('C.X',10.0,1.0,0.10,NULL,NULL,NULL,'by_lot'),
    ('D.X',10.0,NULL,0.10,1.0,1.0,NULL,'by_lot')""")
_c5.execute(f"COPY s TO '{_SP.as_posix()}' (FORMAT PARQUET)")
_gaps = dict(spec_gaps(_c5, f"read_parquet('{_SP.as_posix()}')"))
ok("by_amount 缺费率**也**判缺项（曾是缺口 ⇒ RB 能过守卫）",
   "A.X" in _gaps and "手续费" in _gaps["A.X"], str(_gaps))
ok("by_lot 缺费率判缺项（既有行为）", "C.X" in _gaps, str(_gaps))
ok("缺 tick 仍判缺项", "D.X" in _gaps and "tick" in _gaps["D.X"], str(_gaps))
ok("费率齐备的不报缺项（不误报）", "B.X" not in _gaps, str(_gaps))

# ---------------------------------------------------------------------------
# == 9. bars 的 `is_main` 列（换月判据，2026-10-13 第 5 轮）==
# ---------------------------------------------------------------------------
# 为什么钉住：真库换月当天旧主力**立刻变次主力** ⇒ `in_universe`（主力∪次主力）**仍为 True**
# ⇒ 引擎若只按 `in_universe` 判换月，**在真数据上一次都不触发**（实测 PB 20261014）。
# 装配器必须同时输出 `is_main`；这一列**静默消失**就会让换月机制整体失效（而别的判据全绿）。
_cols9 = [r[0] for r in duckdb.connect().execute(
    f"DESCRIBE SELECT * FROM read_parquet('{Path(bars).as_posix()}')").fetchall()]
ok("bars 带 `is_main` 列（换月判据的正本）", "is_main" in _cols9, str(_cols9))
ok("bars 仍带 `in_universe` 列（可交易集合＝主力∪次主力，语义未变）",
   "in_universe" in _cols9, str(_cols9))

# ---------------------------------------------------------------------------
# == 10. 换月价差 `roll_gap`（2026-10-14 缺陷单 F-3 ②）==
# ---------------------------------------------------------------------------
# 为什么单列一节：这是**唯一**一处把"主力连续码拼接点的假收益"改回真值的记账，
# 而它出错的方式**全是静默的** —— 记 0 / 记两次（1m 下一个换月日几十根 bar）/
# 符号记反 / 缺列时行为变了。四条都要有钉子，且金额必须**可手算**。
print("== 10. 换月价差 roll_gap（合成 fixture + 真 exe）==")
import shutil as _sh3                                            # noqa: E402
_ROLL = TMP / "roll"
_sh3.rmtree(_ROLL, ignore_errors=True)
_ROLL.mkdir(parents=True, exist_ok=True)


def _mkpq(path: Path, cols: str, rows: list) -> str:
    c = duckdb.connect()
    c.execute(f"COPY (SELECT * FROM (VALUES {','.join(f'({r})' for r in rows)}) "
              f"AS v({cols})) TO '{path.as_posix()}' (FORMAT PARQUET)")
    c.close()
    return str(path)


def _run_fut(bars: str, dec: str, specs: str, extra: list | None = None):
    cmd = [str(EXE), "backtest", "--market", "fut", "--bars", bars, "--decisions", dec,
           "--specs", specs, "--capital", "10000", "--slippage-ticks", "0", "--json"] \
        + list(extra or [])
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    o = json.loads(r.stdout) if r.stdout.strip().startswith("{") else {}
    return r, (o.get("data", o) or {})


# 合成场景（乘数 10 / tick 1 / 保证金 10% / 开平各 1 元/手 / 滑点 0 / 本金 10000）：
#   · D1 09:00 决策 → 09:01 开盘 3000 成交 ⇒ 手续费 1，现金 9999
#   · D2 首根 bar 带 roll_gap = +29 ⇒ 记账 = 29 × 1 手 × 乘数 10 = **290**
#     （D2 收盘 3029：序列里那 +29 是**假收益**，真滚动持仓赚不到）
#   ⇒ 关：权益 = 9999 + 290 = 10289（假收益留在账上）；开：9999 − 290 + 290 = **9999**
_BCOLS = "ts_code, time, trading_day, open, high, low, close, vol, roll_gap"
_DEC = ["'T1.X','2026-10-13 09:00:00','buy',1,NULL,false,0"]
_SPECS = ["'T1.X',10.0,1.0,0.10,1.0,1.0,NULL,'by_lot'"]
_SPECS_P = _mkpq(_ROLL / "specs.parquet",
                 "symbol, multiplier, price_tick, margin_rate, fee_open, fee_close, "
                 "fee_close_today, fee_mode", _SPECS)
_DEC_P = _mkpq(_ROLL / "decisions.parquet",
               "ts_code, time, action, qty, frac, reduce_only, step", _DEC)
_ROWS_D1 = [
    "'T1.X','2026-10-13 09:00:00','20261013',3000.0,3000.0,3000.0,3000.0,1.0,0.0",
    "'T1.X','2026-10-13 09:01:00','20261013',3000.0,3000.0,3000.0,3000.0,1.0,0.0",
]
_ROWS_D2 = [
    "'T1.X','2026-10-14 09:00:00','20261014',3029.0,3029.0,3029.0,3029.0,1.0,{g}",
    "'T1.X','2026-10-14 09:01:00','20261014',3029.0,3029.0,3029.0,3029.0,1.0,{g}",
]
_B_GAP = _mkpq(_ROLL / "bars_gap.parquet", _BCOLS,
               _ROWS_D1 + [r.format(g="29.0") for r in _ROWS_D2])
_B_ZERO = _mkpq(_ROLL / "bars_zero.parquet", _BCOLS,
                _ROWS_D1 + [r.format(g="0.0") for r in _ROWS_D2])
# 没有 roll_gap 列的 bars（= 加这一列之前的形态，含 in_universe）
_B_NOCOL = _mkpq(_ROLL / "bars_nocol.parquet",
                 "ts_code, time, trading_day, open, high, low, close, vol, in_universe",
                 [r.rsplit(",", 1)[0] + ",true"
                  for r in _ROWS_D1 + [x.format(g="29.0") for x in _ROWS_D2]])


def _eq(o: dict) -> float:
    return float(o["equity"][-1][1])          # 权益行 = (交易日, 权益, 现金, 保证金, 浮盈)


_r_on, _o_on = _run_fut(_B_GAP, _DEC_P, _SPECS_P)
_r_off, _o_off = _run_fut(_B_GAP, _DEC_P, _SPECS_P, ["--roll-cost", "off"])
ok("缺省 = roll cost **on**（回显 `fut.costs.roll_cost` True）",
   _o_on.get("fut", {}).get("costs", {}).get("roll_cost") is True,
   str(_o_on.get("fut", {}).get("costs")))
ok("`--roll-cost off` 被接受并回显 False",
   _o_off.get("fut", {}).get("costs", {}).get("roll_cost") is False,
   str(_o_off.get("fut", {}).get("costs")))
ok("开启时期末权益 = 9999（= 1 万 − 手续费 1，假收益被抵消）",
   abs(_eq(_o_on) - 9999.0) < 1e-6, f"{_eq(_o_on)}")
ok("关闭时期末权益 = 10289（= 9999 + 假收益 290）",
   abs(_eq(_o_off) - 10289.0) < 1e-6, f"{_eq(_o_off)}")
ok("**开/关差异恰 = gap 29 × 手 1 × 乘数 10 = 290**",
   abs((_eq(_o_off) - _eq(_o_on)) - 290.0) < 1e-6,
   f"off={_eq(_o_off)} on={_eq(_o_on)} 差={_eq(_o_off) - _eq(_o_on)}")
ok("记账额回显 `roll_cost_total` = 290 且事件数 = 1",
   abs(float(_o_on["fut"]["costs"]["roll_cost_total"]) - 290.0) < 1e-6
   and int(_o_on["fut"]["costs"]["roll_events"]) == 1,
   str(_o_on["fut"]["costs"]))
# 空仓方向相反（合成：sell 1 手）
_DEC_S = _mkpq(_ROLL / "dec_sell.parquet",
               "ts_code, time, action, qty, frac, reduce_only, step",
               ["'T1.X','2026-10-13 09:00:00','sell',1,NULL,false,0"])
_s_on = _run_fut(_B_GAP, _DEC_S, _SPECS_P)[1]
_s_off = _run_fut(_B_GAP, _DEC_S, _SPECS_P, ["--roll-cost", "off"])[1]
ok("空仓符号相反：开启后权益比关闭**多** 290",
   abs((_eq(_s_on) - _eq(_s_off)) - 290.0) < 1e-6,
   f"on={_eq(_s_on)} off={_eq(_s_off)}")
ok("空仓记账额 = −290（negative ⇒ 反向展期把少给的收益加回来）",
   abs(float(_s_on["fut"]["costs"]["roll_cost_total"]) + 290.0) < 1e-6,
   str(_s_on["fut"]["costs"]))
# 反向对照：roll_gap = 0 ⇒ 开与关**逐位相同**
_z_on = _run_fut(_B_ZERO, _DEC_P, _SPECS_P)[1]
_z_off = _run_fut(_B_ZERO, _DEC_P, _SPECS_P, ["--roll-cost", "off"])[1]
_key = lambda o: json.dumps([o["perf"], o["stats"], o["trades"], o["equity"],
                             o["fut"]["costs"]["roll_cost_total"]], sort_keys=True)
ok("roll_gap = 0 ⇒ 开与关**逐位相同**（含绩效/成交/权益）", _key(_z_on) == _key(_z_off),
   "逐位不同 ⇒ 改动破坏了缺省等价")
# 连列都没有 ⇒ 同样逐位相同（= 加这一列之前的形态）
_n_on = _run_fut(_B_NOCOL, _DEC_P, _SPECS_P)[1]
_n_off = _run_fut(_B_NOCOL, _DEC_P, _SPECS_P, ["--roll-cost", "off"])[1]
ok("bars **无 roll_gap 列** ⇒ 开与关逐位相同（旧 bars 行为不变）",
   _key(_n_on) == _key(_n_off), "逐位不同 ⇒ 违反口径铁律")
# 旗标本身 fail-closed（不做静默降级）
_rbad = subprocess.run([str(EXE), "backtest", "--market", "fut", "--bars", _B_GAP,
                        "--decisions", _DEC_P, "--specs", _SPECS_P,
                        "--roll-cost", "yes", "--json"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
ok("`--roll-cost yes` 拒跑（只认 on|off，不静默按缺省）",
   _rbad.returncode != 0 and "on|off" in (_rbad.stdout + _rbad.stderr),
   f"rc={_rbad.returncode} {(_rbad.stdout + _rbad.stderr)[:160]}")
_rx = subprocess.run([str(EXE), "backtest", "--market", "crypto", "--bars", _B_GAP,
                      "--decisions", _DEC_P, "--roll-cost", "off", "--json"],
                     capture_output=True, text=True, encoding="utf-8", errors="replace")
ok("异域 `--market crypto --roll-cost off` 拒跑（不许静默忽略）",
   _rx.returncode != 0 and "--roll-cost" in (_rx.stdout + _rx.stderr),
   f"rc={_rx.returncode} {(_rx.stdout + _rx.stderr)[:160]}")

# ---------------------------------------------------------------------------
# == 11. 装配层：真库 `roll_gap`（C0.DCE 的真实拼接点）==
# ---------------------------------------------------------------------------
# 真数据事实（2026-10-14 实测，只读 ducklake_fut）：
#   · `fut_main` 在 10-13/10-14 两行**都是** C2701（OI 于 10-12 收盘反超）⇒ 逐日 diff 看不到换月；
#   · 而连续码 C0.CZCE **10-14 才真拼接**：10-13 日末 2195 == C2611、10-14 日末 2216 == C2701。
#   ⇒ 判据用**独立路径复算** gap = close(C2701,10-13) − close(C2611,10-13) = 2224 − 2195 = +29，
#     与装配产物比对（把装配 SQL 里的 roll_gap 去掉 ⇒ 这两条必红 = 有牙口）。
print("== 11. 装配层 roll_gap（真库 C0.DCE 拼接点）==")
_ASM = TMP / "roll_asm"
_sh3.rmtree(_ASM, ignore_errors=True)
_c0, _c0meta = materialize_bars_fut(
    _strat(["fut:C0.DCE"], ("20240101", "20261014")), _ASM, freq="1d")
_c = duckdb.connect()
_c0cols = [r[0] for r in _c.execute(
    f"DESCRIBE SELECT * FROM read_parquet('{Path(_c0).as_posix()}')").fetchall()]
ok("bars 带 `roll_gap` 列", "roll_gap" in _c0cols, str(_c0cols))
_rg = _c.execute(f"""SELECT trading_day, roll_gap, close FROM read_parquet(
    '{Path(_c0).as_posix()}') WHERE roll_gap <> 0 ORDER BY trading_day""").fetchall()
ok("C0.DCE 有且仅有 1 个换月 bar（20261014）",
   len(_rg) == 1 and _rg[0][0] == "20261014", str(_rg))
# 独立复算：**不复用装配 SQL**（目录直接读 `fut_kline`），所以装配里那一列被删掉时
# 这里照样算出 29 ⇒ 下面的断言必红（= 判据有牙口的构造前提）。
from strategy import dblink as _dblk                              # noqa: E402
_cf = duckdb.connect()
_dblk.attach_fut(_cf)
_exp = _cf.execute("""
    SELECT (SELECT close FROM fut.fut_kline WHERE symbol='C2701.DCE' AND freq='1d'
              AND trading_day=DATE '2026-10-13')
         - (SELECT close FROM fut.fut_kline WHERE symbol='C2611.DCE' AND freq='1d'
              AND trading_day=DATE '2026-10-13')""").fetchone()[0]
_cf.close()
ok(f"roll_gap = 新码(2224) − 旧码(2195) = {_exp}（独立复算，非自证）",
   bool(_rg) and abs(_rg[0][1] - _exp) < 1e-9, f"{_rg} vs 复算 {_exp}")
ok("真实合约恒 0（C 无拼接 = 0 行）—— 与连续码判据同源",
   _c.execute(f"""SELECT count(*) FROM read_parquet('{Path(_c0).as_posix()}')
                  WHERE roll_gap IS NULL""").fetchone()[0] == 0)
ok("meta['roll'] 回显口径与覆盖度（model=拼接点实测）",
   _c0meta["roll"]["model"] == "splice_verified" and _c0meta["roll"]["bars"] == len(_rg),
   str(_c0meta.get("roll")))
# 反例对照（**口径的证据**）：PB0.SHFE 的 fut_main 换月日 = 10-14，但连续码当天**没拼接**
# （逐根仍等 PB2611）⇒ 实测口径下**不该**产生换月 bar。若改回"按 fut_main diff 收"，
# 这里会冒出一个假成本（本仓 2026-10-14 实测：PB2611=16280 / PB2612=16165 / 序列=16280）。
_pb, _pbmeta = materialize_bars_fut(
    _strat(["fut:PB0.SHFE"], ("20261001", "20261014")), _ASM, freq="5m",
    spec_override={"PB": {"price_tick": 5.0, "fee_mode": "by_lot",
                          "fee_open": 3.0, "fee_close": 3.0, "fee_close_today": 0.0}})
_pbrg = duckdb.connect().execute(f"""SELECT count(*) FROM read_parquet(
    '{Path(_pb).as_posix()}') WHERE roll_gap <> 0""").fetchone()[0]
ok("PB0.SHFE（fut_main 换月但序列未拼接）**无**换月 bar ⇒ 不产生假成本",
   _pbrg == 0, f"{_pbrg} 个（口径若退化成 fut_main diff 就会 ≥1）")

# ---------------------------------------------------------------------------
# == 12. `unmodeled` 按市场分派（F-3 ①）==
# ---------------------------------------------------------------------------
# 缺陷原文：A 股/ETF 的清单里写着"精确涨跌幅限制（10/20/20/30% 板块规则 + 新股前 5 日
# 不设限）"，而它曾被原样挂在**期货/ETF** 面板上 ⇒ 错误信息进研究报告。
# 这里双向钉住：A 股清单**逐字仍含**它自己的条目、且**不含**期货条目；
# 期货清单**不含**任何 A 股制度条目、且**写清涨跌停为什么**未建模。
print("== 12. unmodeled 按市场分派 ==")
_alpha = Path(r"E:\A-data\scripts\md_tools\src\alpha_panel.rs").read_text(encoding="utf-8")
_ablk = _alpha.split("pub const UNMODELED: &[&str] = &[", 1)[1].split("];", 1)[0]
ok("A 股/ETF 清单仍含其专属条目（10/20/20/30% + 新股，逐字未变）",
   "10/20/20/30%" in _ablk and "新股" in _ablk)
ok("A 股/ETF 清单**不含**期货条目（换月/展期/整手保证金/主力连续）",
   not any(k in _ablk for k in ("换月", "展期", "roll", "整手", "主力连续")),
   _ablk[:200])
_u = "\n".join(_o_on["fut"]["unmodeled"])
ok("期货清单**不含** A 股制度条目（新股 / 10-20-30 板块规则 / ST / 行业中性）",
   not any(k in _u for k in ("新股", "10/20/20/30", "ST 状态", "行业中性")), _u[:200])
ok("期货清单写清涨跌停**为什么**未建模（逐日涨跌停价 + 只有当日快照）",
   "涨跌停" in _u and "当日快照" in _u, _u[:200])
ok("期货清单回显换月价差生效状态", "换月价差" in _u, _u[:200])
_u_off = "\n".join(_o_off["fut"]["unmodeled"])
ok("关闭换月价差时清单改为「未建模」并点名旗标",
   "换月价差" in _u_off and "未建模" in _u_off and "--roll-cost off" in _u_off,
   _u_off[:200])
_u_no = "\n".join(_n_on["fut"]["unmodeled"])
ok("bars 无 roll_gap 列时清单点名是列的问题（不是沉默）",
   "roll_gap" in _u_no and "未建模" in _u_no, _u_no[:200])

print(f"\n结果：PASS={PASS} FAIL={FAIL} SKIP=0")
sys.exit(1 if FAIL else 0)
