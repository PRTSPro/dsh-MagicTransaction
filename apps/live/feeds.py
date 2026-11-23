# -*- coding: utf-8 -*-
r"""feeds.py —— 行情/数据面：**水位守门 + 物化复用 + 原始价查询**（只读，不写任何库）。

为什么单开一层：实盘最贵的错误是"拿昨天的数据当今天算"或"指标没到就出信号"。
本层把"目标日必须已入库"做成**硬判据**（fail-closed），并把策略层既有的物化路径
（`sources.materialize_bars_lake` / `materialize_ind_lake`）原样复用 —— 口径与回测逐位一致。
"""
from __future__ import annotations

import datetime as _dt

import duckdb

from . import config


def _con():
    con = duckdb.connect(":memory:")
    con.execute("SET threads=4; SET memory_limit='4GB'")
    config.lake_attach(con, config.BIZ_KEY)
    return con


def latest_trade_day() -> str:
    """业务层最新交易日（YYYYMMDD）——日线信号的可算上界。"""
    con = _con()
    try:
        d = con.execute("SELECT max(trade_date) FROM biz.day_adj").fetchone()[0]
        return d.strftime("%Y%m%d")
    finally:
        con.close()


def ind_latest_day() -> str:
    con = _con()
    try:
        config.lake_attach(con, config.IND_KEY, alias="indlake")
        d = con.execute("SELECT max(trade_date) FROM indlake.ind_day").fetchone()[0]
        return d.strftime("%Y%m%d")
    finally:
        con.close()


def trade_days_after(d8: str, upto: str | None = None) -> int:
    """严格晚于 `d8`、且不晚于 `upto`（缺省 = 库内最新交易日）的**交易日个数**。

    🔴 信号时效判定的**唯一口径**（2026-10-13 加，起因见 `cli.cmd_signals` 注释）：
    买入候选只在**信号日之后的下一个交易日开盘**有效 —— 只要其后已经走完 ≥1 个交易日，
    这条候选就**不能再拿来下单**。修前系统没有这个口径，Agent 只能自己拼表 ⇒
    把 09-08/10-08 的历史信号与今日清点并列（还带着"建议 7700 股"），老板差点照旧信号下单。

    ⚠️ **2026-10-21（C4）起：本函数不再是时效判据** —— 它的上界是**数据水位**，水位停住
    （日更没跑）时它恒 0 ⇒ 实测 31 个交易日前的候选仍判"有效"。时效一律走
    `calendar_days_between()`（墙钟 + 交易日历，过期即 fail-closed）。本函数保留给
    "两个**已入库**交易日之间隔了几个交易日"这类**纯水位**问题，别再拿它判时效。
    """
    con = _con()
    try:
        d = _norm(d8)
        hi = _norm(upto) if upto else latest_trade_day()
        if hi <= d:
            return 0
        return int(con.execute(
            "SELECT count(*) FROM (SELECT DISTINCT trade_date FROM biz.day_adj) "
            "WHERE strftime(trade_date,'%Y%m%d') > ? AND strftime(trade_date,'%Y%m%d') <= ?",
            [d, hi]).fetchone()[0])
    finally:
        con.close()


# ---------------------------------------------------------------- 交易日历（墙钟口径）
# 🔴 C4（2026-10-21 实盘审查）：信号时效与"应到日"判定**必须锚在交易日历**，不许锚在
#   数据水位 —— `trade_days_after` 的上界是 `biz.day_adj` 水位，水位停住（日更没跑）时它恒 0
#   ⇒ 实测：水位冻结在 20260828、今天 20261021，31 个交易日前的老候选仍报
#   `actionable=True`（带当时的建议股数）。日历过期（领先不足 45 天）⇒ **fail-closed 抛错**，
#   **绝不静默退回水位**（退回 = 假绿，正是本模块要防的那类错）。
#   唯一正本 = `scripts\v2\交易日历.py`（`load_calendar` 自带 45 天水平线守卫）。

class CalendarGuardError(RuntimeError):
    """交易日历不可用（缺失/缺列/无开市日/水平线不足）—— fail-closed，**不许退回水位口径**。"""


def _calendar_mod():
    """日历模块（唯一正本，不在本应用里重写一遍"哪几天开市"）。"""
    import sys
    v2 = str(config.V2)
    if v2 not in sys.path:
        sys.path.insert(0, v2)
    import 交易日历 as _c
    return _c


def calendar():
    """载入交易日历（**含 45 天水平线守卫**）—— 过期即抛 `CalendarGuardError`。"""
    mod = _calendar_mod()
    try:
        return mod.load_calendar()
    except mod.CalendarTooOld as e:            # 缺失/缺列/无开市日/领先天数不足
        raise CalendarGuardError(str(e)) from e


def calendar_open_days() -> list[str]:
    """日历上的全部开市日（升序，YYYYMMDD）。"""
    mod = _calendar_mod()
    return mod.open_days(calendar())


def calendar_days_between(d_from: str, d_to: str) -> int:
    """**严格**晚于 `d_from`、且不晚于 `d_to` 的日历交易日个数（墙钟口径，与库内水位无关）。

    C4 的唯一时效口径：信号过期判定 = 信号日之后**日历上**已经走完几个交易日。
    """
    a, b = _norm(d_from), _norm(d_to)
    if b <= a:
        return 0
    return sum(1 for d in calendar_open_days() if a < d <= b)


def calendar_due_day(now=None) -> str:
    """日历上「**应已收盘**」的最近交易日（15:30 前不含当日）—— `run`/`daily` 的缺省目标日。

    为什么不用库内水位当缺省目标日（C1）：水位是**结果**，拿它当目标会让守门那一维
    恒真（水位停住 ⇒ 永远"目标日 = 水位"⇒ 永远 PASS）。改成"日历说该是哪天"后，
    水位落后就是**可判红**的事实，而不是被目标日吞掉。
    """
    import datetime as _d
    mod = _calendar_mod()
    cal = calendar()                      # 先载入（过期即抛 CalendarGuardError，**不去碰**别的属性）
    now = now or _d.datetime.now()
    days = mod.trade_days_upto(cal, now=now)
    if not days:
        raise CalendarGuardError("交易日历里没有早于今天的开市日（日历异常，先跑交易日历刷新）")
    return days[-1]


def waterline_lag(waterline: str, now=None) -> int:
    """库内水位落后「应到日」的交易日数（0 = 日更已完成；>0 = 日更没跑够）。

    盘中不会误判：`calendar_due_day` 在 15:30 前不含当日（当日数据本来就还没成 bar）。
    """
    return calendar_days_between(waterline, calendar_due_day(now))


def etf_latest_day() -> str:
    r"""**ETF 事实层**最新交易日（YYYYMMDD）—— `bars="etf"` 策略的水位判据。

    🔴 为什么单开：ETF 策略的数据源是独立事实层（`fact\etf\etf_day`，由
    `scripts\v2\路径.py::FACT_ROOT` 决定；**旧名** `parquet_v2\etf\etf_day` = 2026-10-17
    三层迁移前的 E 盘路径，该目录已删），
    与业务层 `biz.day_adj`/`indlake.ind_day` **不是同一条链路**（ETF 日更是 ⑥c 步）。
    用 biz/ind 水位判 ETF 会给出**假绿**（biz 到了、ETF 层没到 ⇒ 拿旧数据出信号）。
    """
    import duckdb as _dd
    con = _dd.connect(":memory:")
    try:
        # 2026-10-17 三层迁移：原先是字符串里的 `'E:/A-data/parquet_v2/...'` 字面量，
        # 批量替换后成了**两个字符串隐式拼接**（SQL 里出现 FACT_ROOT.as_posix() = SQL 语法错），
        # 这里改成真 f-string（对象是 config.FACT_ROOT，单一来源在 scripts\v2\路径.py）。
        d = con.execute(
            f"SELECT max(trade_date) FROM read_parquet("
            f"'{config.FACT_ROOT.as_posix()}/etf/etf_day/*.parquet')").fetchone()[0]
        return d.strftime("%Y%m%d")
    finally:
        con.close()


def fut_latest_day(freq: str = "1d") -> str:
    """**期货库**最新交易日（YYYYMMDD）—— `bars="fut:..."` 策略的水位判据。

    🔴 为什么单开（与 `etf_latest_day` 同理）：期货是**独立域 + 独立库**（`ducklake_fut`），
    与 biz/ind **不是一条链路**（日更是独立脚本）。用 biz/ind 水位判期货会**假绿**
    （biz 到了、期货库没到 ⇒ 拿旧数据出信号）。
    ⚠️ 口径：一律用 `trading_day`（**夜盘归下一交易日**后的交易日列），**不是 `ts` 的自然日**；
    按自然日比会**错一天 = 前视一天**（见 `.agents/docs/期货域.md`）。
    """
    con = _con()
    try:
        config.lake_attach(con, "fut", alias="futlake")
        # 🔴 **必须按 `freq` 过滤**（2026-10-13 端到端实测踩到）：期货库各周期水位**不同** ——
        # 实测 `1m` 已到 2026-10-13 而 **`1d` 只到 2026-10-12**（当日日线要收盘后才成 bar）。
        # 首版读全周期 `max(trading_day)` ⇒ 对 `fut:1d` 策略判 **PASS**，而当日日线根本没有
        # ⇒ 报告显示"候选 0 只"，**看着像"今天没事做"、实际是"数据没到"** ——
        # 正是这道闸门要防的那类假绿。
        d = con.execute("SELECT max(trading_day) FROM futlake.fut_kline WHERE freq = ?",
                        [freq]).fetchone()[0]
        return d.strftime("%Y%m%d")
    finally:
        con.close()


def bars_spec_of(path: str) -> str:
    """**轻量**读策略文件的 `bars` 源（不执行策略、不 import）—— 只为选水位判据。

    🔴 为什么不直接 `load()`：`_run_book` 的既有失败优先级是"**先判水位、再读策略**"
    （回归 `t_daily_guard` 钉住：水位不过 ⇒ `no_data` 优先于"读策略失败"）。
    把 load 提前会把这个优先级反过来 ⇒ 用正则从源码里取 bars 键，读不到就按 A 股口径。
    """
    import re
    try:
        txt = open(path, encoding="utf-8", errors="ignore").read()
    except OSError:
        return ""
    # 双引号/单引号两种写法各试一次（⚠️ 别写成一个含两种引号的字符类：raw 串里的 " 会截断字符串）
    m = re.search(r'"bars"\s*:\s*"([^"]+)"', txt) or re.search(r"'bars'\s*:\s*'([^']+)'", txt)
    return m.group(1) if m else ""


def _wl_etf(t: str, dom, spec: str) -> dict:
    """ETF 事实层水位（`bars="etf"`）—— biz/ind 与本域无关，用它们会假绿/假红。"""
    etf = etf_latest_day()
    ok = t <= etf
    return {"target": t, "source": "etf", "etf_latest": etf, "ok": ok,
            "notes": [] if ok else [
                f"ETF 事实层最新交易日 {etf} < 目标日 {t}（ETF 日更 ⑥c 未完成？"
                rf"先跑 scripts\v2\落地\ETF日更.py）"]}


def _wl_fut(t: str, dom, spec: str) -> dict:
    """期货库水位（`bars="fut:…"`）—— 独立库 + **夜盘归下一交易日** ⇒ 只判 ducklake_fut。

    ⚠️ **按策略实际周期判**（`fut:1d` ⇒ 只看日线水位）：各周期水位不同，
    读全周期会把"当日日线还没成 bar"误判成 PASS（见 `fut_latest_day` 注释）。
    周期解析用**表声明的 `freq_of`**（与回测同一条：`sources.fut_freq`）。
    """
    _fq = dom.freq_of(spec)
    fut = fut_latest_day(_fq)
    ok = t <= fut
    return {"target": t, "source": "fut", "fut_latest": fut, "fut_freq": _fq, "ok": ok,
            "notes": [] if ok else [
                f"期货库（{_fq}）最新交易日 {fut} < 目标日 {t}（期货日更未完成？"
                f"先跑 scripts\\v2\\落地\\期货日更.py；口径是 trading_day，夜盘归下一交易日）"]}


def _wl_biz_ind(t: str, dom, spec: str) -> dict:
    """业务层 + 指标库水位（A 股口径；也是"未声明 bars / 显式快照路径"的既有回落）。"""
    biz = latest_trade_day()
    ind = ind_latest_day()
    notes = []
    ok = True
    if t > biz:
        ok = False
        notes.append(f"业务层最新交易日 {biz} < 目标日 {t}（日更未完成？先跑日更十步或改 --date）")
    if t > ind:
        ok = False
        notes.append(f"指标库最新日 {ind} < 目标日 {t}（build-ind 未完成：策略 REQUIRES 的 kdj_j/atr_14 会缺）")
    return {"target": t, "biz_latest": biz, "ind_latest": ind, "ok": ok, "notes": notes}


#: **水位判据表**（域键 → 判据函数）—— 2026-10-18 task-3 阶段 3。
#: 为什么要有它：此前 `gate` 用 `_spec.startswith("etf")` / `startswith("fut")` 现判，
#: 那是**第二份判域实现**（与 `strategy.sources.DOMAINS` 手工同步）。现在域由**同一张表**判定，
#: 这里只声明"每个域的水位怎么取"。
_WATERLINE = {"ashare": _wl_biz_ind, "etf": _wl_etf, "fut": _wl_fut}


def gate(target: str, strat=None, spec: str | None = None) -> dict:
    """数据守门：目标日必须 <= 数据源水位；返回判据明细（供 doctor/报告引用）。

    ⚠️ 这是**唯一**能防"用旧数据出信号"的闸门：日更 17:30 才落当天数据，
    盘后运行前若水位没到 T，必须报错停手（`ok=False`），绝不"就近取前一天"。

    🔴 水位按**域**判（表：`_WATERLINE` + `strategy.sources.resolve_domain`）：
    ETF 判 ETF 事实层、期货判 ducklake_fut（按策略周期）、A 股判 biz+ind。
    策略没声明 `bars` / 显式 parquet 快照路径 ⇒ 按既有 A 股口径（biz+ind）。

    🔴 **没有水位判据的域一律 fail-closed**（2026-10-18，阶段 3）：宁可报"本域没有水位闸门"，
    也绝不回落到 A 股口径 —— 那正是本模块存在的理由要防的**假绿**（数据没到却判 PASS）。
    此前这种情形会静默按 A 股 biz/ind 判（加密策略在实盘侧即此路径）。
    """
    t = _norm(target)
    _spec = str(spec or (getattr(strat, "config", {}) or {}).get("bars") or "")
    from strategy.sources import resolve_domain
    _dom = resolve_domain(_spec)
    if _dom is None:
        return _wl_biz_ind(t, None, _spec)          # 未声明/显式快照：既有 A 股口径
    _fn = _WATERLINE.get(_dom.key)
    if _fn is None:
        return {"target": t, "source": _dom.key, "ok": False, "notes": [
            f"域 {_dom.key!r}（bars={_spec!r}）在实盘侧**没有水位判据** ⇒ 判据 fail-closed。"
            f"请为该域接一条水位闸门（`apps\\live\\feeds.py::_WATERLINE`）后再跑："
            f"用别的域的水位判会**假绿**（数据没到却判 PASS）——这是本闸门要防的那类错。"]}
    return _fn(t, _dom, _spec)


def _norm(date: str) -> str:
    d = str(date).replace("-", "")
    return d


def materialize(strat, end: str, work_dir=None) -> dict:
    """物化 bars（双视图）+ ind 快照（与回测同一条代码路径）。

    返回 {bars, ind, ind_sql, seconds, rows, codes}；产物落 `data/work/<策略>/<end>/`。
    """
    import sys
    import time
    if str(config.APPS) not in sys.path:
        sys.path.insert(0, str(config.APPS))
    from strategy.sources import (DEFAULT_DOMAIN, lake_ind_sql, materialize_bars_etf,
                                  materialize_bars_fut, materialize_bars_lake,
                                  materialize_ind_lake, resolve_domain)

    end = _norm(end)
    out = (work_dir or (config.WORK_DIR / strat.name / end))
    out.mkdir(parents=True, exist_ok=True)
    um = str(strat.config.get("universe_mode") or "union")
    spec = str(strat.config.get("bars") or DEFAULT_DOMAIN.spec_default)
    t0 = time.perf_counter()
    # 🔴 源分流（2026-10-11 P4.1：此前**写死 lake** ⇒ ETF 策略（bars="etf"）会拿业务层的
    #    A 股宽表当行情（池解析到 ETF 代码但价格来自 lake ⇒ 空表或错价））。
    # 🔴 2026-10-18（task-3 阶段 3）：**改查同一张域表** —— 此前这里抄了一份三路 if/elif
    #    （`is_etf_spec` / `is_fut_spec` / else lake），与 `strategy/pipeline.py` 的数据源分派是
    #    同一份知识的**第二实现**，靠人记着同步（架构审查 §2.3 #6）。现在域 = `resolve_domain(spec)`，
    #    这里只声明"每个域的装配怎么调"。
    _dom = resolve_domain(spec)
    # 未判出域（策略没声明 bars / 显式 parquet 快照路径）⇒ 既有行为按**缺省域**（A 股 lake）装配
    _dkey = _dom.key if _dom is not None else DEFAULT_DOMAIN.key
    _ASSEMBLE = {
        "ashare": lambda: materialize_bars_lake(strat, out, period=(None, end),
                                                universe_mode=um),
        "etf": lambda: materialize_bars_etf(strat, out, period=(None, end),
                                            universe_mode=um),
        # 期货域（2026-10-13 接入）：独立域（`ducklake_fut`，夜盘归下一交易日）。
        # ⚠️ **不接受 `universe_mode`**（期货用 `fut:<码>` 语法 + `in_universe` 列自管成分），
        # 且**多产出 specs 表**（保证金/手续费）—— 出信号不用它，但持仓/保证金展示要用。
        "fut": lambda: materialize_bars_fut(strat, out, period=(None, end),
                                            freq=_dom.freq_of(spec)),
    }
    _asm = _ASSEMBLE.get(_dkey)
    if _asm is None:
        # 🔴 该域在实盘侧没接线 ⇒ **fail-closed**（不许静默按 A 股 lake 装配：那会拿到
        #    "能出信号但全是错的"行情，比报错危险得多）
        raise RuntimeError(
            f"域 {_dkey!r}（bars={spec!r}）在**实盘侧没有装配接线** ⇒ fail-closed。"
            f"新增域必须先在 `apps\\live\\feeds.py::materialize` 接一段装配"
            f"（manifest/水位/ind 口径一并接），否则实盘拿不到该域行情。")
    bars, meta = _asm()
    # 🔴 fail-closed（2026-10-11）：物化出 0 码/0 行必须**立刻报错**，不能返回空表让下游
    #    "出 0 个信号" —— 那与"今天没事做"在报告里长得一模一样（实测：策略 CONFIG 缺 bars 键
    #    ⇒ 退回 lake 源 ⇒ 0 码 0 行，而 live run 仍 ok=true）。
    _codes = int(meta.get("codes") or 0)
    _rows = int(meta.get("rows") or 0)
    if _codes == 0 or _rows == 0:
        raise RuntimeError(
            f"物化出空行情（源={spec}，码={_codes}，行={_rows}）：检查策略 CONFIG 的 bars/universe"
            f" 与数据源水位（ETF 源要 CONFIG['bars']='etf'；期货源要 'fut:1d' 且 `fut_variety` 里"
            f"该品种参数齐备 —— 缺费率/tick 时装配器会 fail-closed）")
    if _dom is not None and not _dom.ind_snapshot:
        # 🔴 **期货/加密必须跳过 ind 物化整段**（2026-10-13）：`lake_ind_sql()` 要求策略声明
        # `fin_sql`，而**期货策略没有 `fin_sql`**（它不需要衍生视图）⇒ 照走会在这一步抛
        # "要求策略 CONFIG 声明 fin_sql"，报错方向与真实原因（域不匹配）**完全无关**。
        # 期货信号只读 `bars`（`ctx.sql_signal` 直接查 bars）⇒ ind 传 None 即可。
        # ⚠️ 2026-10-18（阶段 3）：判据从 `is_fut_spec(spec)` 改为读**表字段 `ind_snapshot`**
        #（与 `strategy/pipeline.py` 同一字段、同一语义）。
        ind_sql, ind = None, None
    else:
        ind_sql = lake_ind_sql(strat)
        ind = materialize_ind_lake(strat, bars, out, ind_sql=ind_sql)
    return {"bars": bars, "ind": ind, "ind_sql": ind_sql, "source": spec,
            "seconds": round(time.perf_counter() - t0, 2),
            "rows": meta.get("rows"), "codes": meta.get("codes"),
            "data_version": meta.get("data_version"), "universe_mode": um}


def day_frame(bars_path: str, date: str, codes: list[str] | None = None) -> "object":
    """目标日的**原始价**行情（报告/规模建议用）：ts_code, raw_open/high/low/close, amount, in_universe。"""
    import pandas as pd
    d = _norm(date)
    con = duckdb.connect(":memory:")
    try:
        q = (f"SELECT ts_code, raw_open, raw_high, raw_low, raw_close, vol, amount, in_universe "
             f"FROM read_parquet('{bars_path}') "
             f"WHERE strftime(CAST(time AS TIMESTAMP),'%Y%m%d')='{d}'")   # 期货 time=VARCHAR
        if codes:
            lit = ",".join("'" + str(c).replace("'", "''") + "'" for c in codes)
            q += f" AND ts_code IN ({lit})"
        return con.execute(q).df()
    finally:
        con.close()


def raw_close_map(bars_path: str, date: str) -> dict:
    df = day_frame(bars_path, date)
    return {r.ts_code: float(r.raw_close) for r in df.itertuples(index=False)
            if r.raw_close is not None}


def trading_days(bars_path: str, start: str | None = None, end: str | None = None) -> list[str]:
    """物化 bars 覆盖的交易日（YYYY-MM-DD，升序）—— 台账权益曲线与持有期都用它。"""
    con = duckdb.connect(":memory:")
    try:
        q = "SELECT DISTINCT strftime(CAST(time AS TIMESTAMP),'%Y-%m-%d') AS d " \
            "FROM read_parquet(?)"   # 期货 time=VARCHAR ⇒ 必须 CAST
        params: list = [bars_path]
        cond = []
        if start:
            cond.append(f"d >= '{_iso(start)}'")
        if end:
            cond.append(f"d <= '{_iso(end)}'")
        if cond:
            q += " WHERE " + " AND ".join(cond)
        q += " ORDER BY d"
        return [r[0] for r in con.execute(q, params).fetchall()]
    finally:
        con.close()


def close_matrix(bars_path: str, codes: list[str], days: list[str]) -> dict:
    """(code, day) → 原始收盘价（权益曲线/持有期市值用）；缺失键不出现在结果里。"""
    if not codes or not days:
        return {}
    con = duckdb.connect(":memory:")
    try:
        cl = ",".join("'" + str(c).replace("'", "''") + "'" for c in codes)
        d0, d1 = days[0], days[-1]
        rows = con.execute(
            f"SELECT ts_code, strftime(CAST(time AS TIMESTAMP),'%Y-%m-%d'), raw_close "
            f"FROM read_parquet('{bars_path}') "
            f"WHERE ts_code IN ({cl}) "
            f"AND strftime(CAST(time AS TIMESTAMP),'%Y-%m-%d') BETWEEN '{d0}' AND '{d1}'"
        ).fetchall()
        return {(r[0], r[1]): float(r[2]) for r in rows if r[2] is not None}
    finally:
        con.close()


def _iso(date: str) -> str:
    d = _norm(date)
    return f"{d[:4]}-{d[4:6]}-{d[6:8]}"


def today() -> str:
    return _dt.date.today().strftime("%Y%m%d")


def last_raw_close(codes: list) -> dict:
    """最近一个交易日的**原始收盘价**（盘中/盘后快照的涨跌基准）—— 直接查库，不物化。"""
    if not codes:
        return {}
    con = _con()
    try:
        config.lake_attach(con, config.BIZ_KEY)
        lit = ",".join("'" + str(c).replace("'", "''") + "'" for c in codes)
        rows = con.execute(f"""
            WITH d AS (SELECT max(trade_date) AS d FROM biz.day_adj)
            SELECT x.ts_code, x.close / f.adj_factor
            FROM biz.day_adj x JOIN d ON x.trade_date = d.d
            JOIN biz.raw_adj_factor f
              ON f.ts_code = x.ts_code AND f.trade_date = strftime(x.trade_date, '%Y%m%d')
            WHERE x.ts_code IN ({lit})""").fetchall()
        return {r[0]: float(r[1]) for r in rows if r[1] is not None}
    finally:
        con.close()


def last_trade_day() -> str:
    """上一交易日（YYYYMMDD）—— 与 latest_trade_day 同义，语义化别名供实时路径用。"""
    return latest_trade_day()
