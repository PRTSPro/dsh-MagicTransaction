# -*- coding: utf-8 -*-
r"""store.py —— 实盘台账（自有 `live.duckdb`，**事实表 append-only + 持仓为派生视图**）。

设计要点（照参考系统与 sim_train 的教训）：
  · **成交是事实，持仓是派生**：只记 `fills`（买/卖/费用）与 `cash_moves`（出入金），
    当前持仓由成交聚合而来 —— 单一真相，避免"持仓表与成交表互相矛盾"这类静默失真；
  · **幂等**：同一 (strategy, ts_code, date, side, price, qty) 重复录入默认拒（`--force` 才写），
    防止手滑双击把仓位记成两倍；
  · **不静默**：所有写操作都返回写入行/影响，`--json` 可见；
  · 单写者纪律：本库只由本应用写（行情库只读），进程内用一把锁串行化写。

表：
  accounts(strategy PK, name, initial_capital, created_at, note)
  fills(strategy, ts_code, side, date, price, qty, fee, note, created_at)
  cash_moves(strategy, date, amount, kind, note, created_at)
  signals(strategy, date, ts_code, kind, payload, created_at)
  runs(strategy, date, verdict, args, summary, seconds, created_at)
  evals(strategy, signal_date, ts_code, d1, d5, d20, mfe, mae, created_at)
"""
from __future__ import annotations

import datetime as _dt
import json
import threading
from pathlib import Path

import duckdb

from . import config

_LOCK = threading.Lock()

SCHEMA_SQL = [
    """CREATE TABLE IF NOT EXISTS accounts(
           strategy VARCHAR PRIMARY KEY, name VARCHAR, initial_capital DOUBLE,
           created_at TIMESTAMP, note VARCHAR,
           strategy_file VARCHAR, universe VARCHAR, params VARCHAR)""",
    """CREATE TABLE IF NOT EXISTS fills(
           strategy VARCHAR, ts_code VARCHAR, side VARCHAR, date DATE, price DOUBLE,
           qty BIGINT, fee DOUBLE, note VARCHAR, created_at TIMESTAMP)""",
    """CREATE TABLE IF NOT EXISTS cash_moves(
           strategy VARCHAR, date DATE, amount DOUBLE, kind VARCHAR, note VARCHAR,
           created_at TIMESTAMP)""",
    """CREATE TABLE IF NOT EXISTS signals(
           strategy VARCHAR, date DATE, ts_code VARCHAR, kind VARCHAR, payload VARCHAR,
           created_at TIMESTAMP)""",
    """CREATE TABLE IF NOT EXISTS runs(
           strategy VARCHAR, date DATE, verdict VARCHAR, args VARCHAR, summary VARCHAR,
           seconds DOUBLE, created_at TIMESTAMP)""",
    """CREATE TABLE IF NOT EXISTS corrections(
           strategy VARCHAR, ts_code VARCHAR, side VARCHAR, date DATE,
           price DOUBLE, qty BIGINT, fee DOUBLE, note VARCHAR, reason VARCHAR,
           created_at VARCHAR, deleted_at TIMESTAMP)""",
    """CREATE TABLE IF NOT EXISTS snapshots(
           strategy VARCHAR, date DATE, ts TIMESTAMP, scope VARCHAR,
           n_codes BIGINT, n_missing BIGINT, path VARCHAR, sources VARCHAR,
           created_at TIMESTAMP, partial BOOLEAN, as_of VARCHAR)""",
    """CREATE TABLE IF NOT EXISTS evals(
           strategy VARCHAR, signal_date DATE, ts_code VARCHAR, d1 DOUBLE, d5 DOUBLE,
           d20 DOUBLE, mfe DOUBLE, mae DOUBLE, created_at TIMESTAMP)""",
]


def _now() -> str:
    return _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _ts_key(date: str, created_at: str | None) -> str:
    """台账内的时间序键（DATE + created_at → 可比较字符串）—— as-of 重放用（C5）。"""
    d = str(date)[:10]
    t = str(created_at or "")[11:19] or "00:00:00"
    return f"{d} {t}"


def connect(write: bool = True) -> duckdb.DuckDBPyConnection:
    """打开台账库（自建目录；读写都走这里 —— 避免同进程混开不同配置）。"""
    config.ensure_dirs()
    con = duckdb.connect(str(config.DB_PATH), read_only=not write)
    con.execute("SET threads=2; SET memory_limit='1GB'")   # 台账很小，温和上限
    if write:
        for sql in SCHEMA_SQL:
            con.execute(sql)
        # 幂等升级（2026-10-09）：账户要记住"怎么建的"，run --all 才能复现每个账本
        for col, typ in (("strategy_file", "VARCHAR"), ("universe", "VARCHAR"),
                         ("params", "VARCHAR")):
            con.execute(f"ALTER TABLE accounts ADD COLUMN IF NOT EXISTS {col} {typ}")
        for col, typ in (("partial", "BOOLEAN"), ("as_of", "VARCHAR")):
            con.execute(f"ALTER TABLE snapshots ADD COLUMN IF NOT EXISTS {col} {typ}")
    return con


# ---------------------------------------------------------------- 账户

def ensure_account(strategy: str, capital: float | None = None, name: str = "", note: str = "",
                   strategy_file: str | None = None, universe=None, params=None) -> dict:
    """建/取账户；**顺带回填"怎么建的"**（策略文件/池/参数）—— run --all 靠它复现每个账本。"""
    uni = None if universe is None else json.dumps(universe, ensure_ascii=False)
    prm = None if params is None else json.dumps(params, ensure_ascii=False)
    with _LOCK, connect() as con:
        row = con.execute("SELECT strategy, name, initial_capital FROM accounts WHERE strategy=?",
                          [strategy]).fetchone()
        if row is None:
            con.execute("INSERT INTO accounts VALUES (?,?,?,?,?,?,?,?)",
                        [strategy, name or strategy,
                         float(capital if capital is not None else config.DEFAULT_CAPITAL),
                         _now(), note, strategy_file, uni, prm])
        else:
            for col, val in (("strategy_file", strategy_file), ("universe", uni), ("params", prm)):
                if val is not None:
                    con.execute(f"UPDATE accounts SET {col}=? WHERE strategy=?", [val, strategy])
        r = con.execute("SELECT strategy, name, initial_capital, strategy_file, universe, params "
                        "FROM accounts WHERE strategy=?", [strategy]).fetchone()
        return {"strategy": r[0], "name": r[1], "initial_capital": float(r[2]),
                "strategy_file": r[3],
                "universe": json.loads(r[4]) if r[4] else None,
                "params": json.loads(r[5]) if r[5] else None}


def list_accounts() -> list:
    """全部账户（run --all 用）——按策略名排序，稳定输出。"""
    con = connect(write=False)
    try:
        rows = con.execute("SELECT strategy, name, initial_capital, strategy_file, universe, params "
                          "FROM accounts ORDER BY strategy").fetchall()
        return [{"strategy": r[0], "name": r[1], "initial_capital": float(r[2]),
                 "strategy_file": r[3],
                 "universe": json.loads(r[4]) if r[4] else None,
                 "params": json.loads(r[5]) if r[5] else None} for r in rows]
    finally:
        con.close()


def get_account(strategy: str) -> dict | None:
    con = connect(write=False)
    try:
        row = con.execute("SELECT strategy, name, initial_capital, strategy_file, universe, params "
                          "FROM accounts WHERE strategy=?", [strategy]).fetchone()
        return None if row is None else {"strategy": row[0], "name": row[1],
                                         "initial_capital": float(row[2]),
                                         "strategy_file": row[3],
                                         "universe": json.loads(row[4]) if row[4] else None,
                                         "params": json.loads(row[5]) if row[5] else None}
    finally:
        con.close()


# ---------------------------------------------------------------- 成交（事实）

def add_fill(strategy: str, ts_code: str, side: str, date: str, price: float, qty: int,
             fee: float = 0.0, note: str = "", force: bool = False) -> dict:
    side = side.lower()
    if side not in ("buy", "sell"):
        raise ValueError(f"side 须为 buy|sell，得到 {side!r}")
    if price <= 0 or qty <= 0:
        raise ValueError(f"price/qty 须为正：{price} / {qty}")
    d = date.replace("-", "")
    d = f"{d[:4]}-{d[4:6]}-{d[6:8]}"
    with _LOCK, connect() as con:
        dup = con.execute(
            "SELECT count(*) FROM fills WHERE strategy=? AND ts_code=? AND side=? AND date=CAST(? AS DATE) "
            "AND abs(price-?)<1e-9 AND qty=?", [strategy, ts_code, side, d, price, qty]).fetchone()[0]
        if dup and not force:
            raise ValueError(f"疑似重复录入（同码同日同向同价同量已存在 {dup} 条）："
                             f"{strategy} {ts_code} {side} {d} {price} x{qty}；确认要记两次请加 --force")
        if side == "sell":
            # 超卖必须**当场拒**（测试 t_store_roundtrip 抓到的真 bug：原先只在 positions()
            # 聚合时才炸 —— 等于"先写进事实表、事后才发现台账不可解释"）。
            # 🔴 C5（2026-10-21 实盘审查）：校验必须是 **as-of（按日期序重放）**，不是全历史净额。
            #   修前只比 `sum(buy) - sum(sell)`（SQL 里没有日期条件）⇒ 只要最终净额非负就放行：
            #   实测"先录 10-10 买入、再补 10-01 卖出"被接受，而 `positions()` 重放到 10-01
            #   当场抛错 ⇒ **整个账本不可读**（不只是"校验不严"）。
            #   现口径：把本次卖出按 (date, created_at) 插进序列后逐笔重放，**任一时点 <0 即拒**
            #   （fail-closed，且给出可修的下一步）。
            rows = con.execute(
                "SELECT side, CAST(date AS VARCHAR), CAST(created_at AS VARCHAR), qty FROM fills "
                "WHERE strategy=? AND ts_code=? ORDER BY date, created_at",
                [strategy, ts_code]).fetchall()
            # 本次卖出排在同日已有成交之后（created_at 只会更晚）
            events = [(_ts_key(r[1], r[2]), r[0], int(r[3])) for r in rows]
            events.append((_ts_key(d, "9999-12-31 23:59:59"), "sell", int(qty)))
            events.sort(key=lambda e: e[0])
            net = 0
            for _k, _side, _qty in events:
                net += _qty if _side == "buy" else -_qty
                if net < 0:
                    _when = _k[:10]
                    raise ValueError(
                        f"卖出超过持仓（as-of 校验）：{ts_code} 在 {_when} 之后为 {net} 股 —— "
                        f"本次 {d} 卖出 {int(qty)} 股，但该日之前的买入只有 {int(qty) + net} 股。"
                        f"按日期序重放后任一时点为负即拒（全历史净额非负也不算数）。"
                        f"改法：① 把卖出日期改到买入之后；② 先补录买入；"
                        f"③ 若是误录，用 `python -m live undo --strategy {strategy} --code {ts_code} "
                        f"--date {_when} --list` 核对后撤销")
        con.execute("INSERT INTO fills VALUES (?,?,?,CAST(? AS DATE),?,?,?,?,?)",
                    [strategy, ts_code, side, d, float(price), int(qty), float(fee), note, _now()])
        return {"strategy": strategy, "ts_code": ts_code, "side": side, "date": d,
                "price": float(price), "qty": int(qty), "fee": float(fee)}


def fills(strategy: str) -> list[dict]:
    con = connect(write=False)
    try:
        cols = [c[0] for c in con.execute("DESCRIBE fills").fetchall()]
        rows = con.execute(
            "SELECT ts_code, side, CAST(date AS VARCHAR), price, qty, fee, note, "
            "CAST(created_at AS VARCHAR) FROM fills WHERE strategy=? ORDER BY date, created_at",
            [strategy]).fetchall()
        return [dict(zip(["ts_code", "side", "date", "price", "qty", "fee", "note", "created_at"], r))
                for r in rows]
    finally:
        con.close()


def positions(strategy: str) -> list[dict]:
    """当前持仓（由成交聚合；含摊薄成本价 —— 只作展示，**策略的 entry_price 用最近一笔买入价**）。"""
    fs = fills(strategy)
    held: dict[str, dict] = {}
    for f in fs:
        c = f["ts_code"]
        h = held.setdefault(c, {"ts_code": c, "qty": 0, "cost": 0.0, "entry_date": f["date"],
                                "entry_price": float(f["price"]), "realized": 0.0})
        if f["side"] == "buy":
            h["cost"] += float(f["price"]) * int(f["qty"]) + float(f["fee"])
            h["qty"] += int(f["qty"])
            h["entry_date"], h["entry_price"] = f["date"], float(f["price"])
        else:
            h["qty"] -= int(f["qty"])
            h["realized"] += (float(f["price"]) * int(f["qty"]) - float(f["fee"]))
            if h["qty"] < 0:
                raise ValueError(f"卖出超过持仓：{c} 在 {f['date']} 后为 {h['qty']} 股")
    out = []
    for h in held.values():
        if h["qty"] > 0:
            h["avg_cost"] = round(h["cost"] / h["qty"], 4) if h["qty"] else 0.0
            out.append(h)
    return sorted(out, key=lambda x: x["ts_code"])


def cash_series(strategy: str) -> dict[str, float]:
    """按日现金（含出入金）：date(YYYY-MM-DD) → cash（收盘后口径）。"""
    con = connect(write=False)
    try:
        acct = get_account(strategy)
        if acct is None:
            raise ValueError(f"账户不存在：{strategy}（先 python -m live init --strategy ...）")
        cash = float(acct["initial_capital"])
        events: list[tuple[str, float]] = []
        for r in con.execute("SELECT CAST(date AS VARCHAR), amount FROM cash_moves WHERE strategy=?",
                             [strategy]).fetchall():
            events.append((r[0], float(r[1])))
        for f in fills(strategy):
            amt = -(float(f["price"]) * int(f["qty"]) + float(f["fee"])) if f["side"] == "buy" \
                else (float(f["price"]) * int(f["qty"]) - float(f["fee"]))
            events.append((f["date"], amt))
        events.sort(key=lambda x: x[0])
        series: dict[str, float] = {}
        cur = cash
        for d, amt in events:
            cur += amt
            series[d] = cur
        return series
    finally:
        con.close()


def add_cash_move(strategy: str, date: str, amount: float, kind: str = "deposit",
                  note: str = "") -> dict:
    d = date.replace("-", "")
    d = f"{d[:4]}-{d[4:6]}-{d[6:8]}"
    with _LOCK, connect() as con:
        con.execute("INSERT INTO cash_moves VALUES (?,CAST(? AS DATE),?,?,?,?)",
                    [strategy, d, float(amount), kind, note, _now()])
    return {"strategy": strategy, "date": d, "amount": float(amount), "kind": kind}


# ---------------------------------------------------------------- 信号 / 运行 / 评估台账

def log_signals(strategy: str, date: str, rows: list[dict], only_missing: bool = False) -> int:
    """写信号台账（同日同策略同码同 kind **先删后写** —— 重跑幂等）。返回**实际写入**行数。

    🔴 C8（2026-10-21 实盘审查）：`eval --backfill` 原先也走这条"先 DELETE 当日全部信号"
    的路径 ⇒ 回填把同日的**真实** `exit_suggest` 与 `buy_candidate` 的完整 payload
    （chg_pct/suggest_shares/stop_ref…）整片替换成 backfill 版（payload 只剩
    `{source:"backfill", raw_close}`），且 `signals` 表没有审计副本 ⇒ **无留痕**。
    现分两种模式：
      · `only_missing=False`（缺省，正式 `run` 用）：先删后写（重跑幂等，真实信号以本次为准）；
      · `only_missing=True`（**回填专用**）：**不删任何已有行**，只补 (ts_code, kind) 缺失的；
        已有真实 payload / exit_suggest 一律原样保留（宁缺不降级）。
    """
    d = date.replace("-", "")
    d = f"{d[:4]}-{d[4:6]}-{d[6:8]}"
    with _LOCK, connect() as con:
        if not only_missing:
            con.execute("DELETE FROM signals WHERE strategy=? AND date=CAST(? AS DATE)", [strategy, d])
        have = set()
        if only_missing:
            have = {(r[0], r[1]) for r in con.execute(
                "SELECT ts_code, kind FROM signals WHERE strategy=? AND date=CAST(? AS DATE)",
                [strategy, d]).fetchall()}
        n = 0
        for r in rows:
            if only_missing and (r["ts_code"], r["kind"]) in have:
                continue
            con.execute("INSERT INTO signals VALUES (?,CAST(? AS DATE),?,?,?,?)",
                        [strategy, d, r["ts_code"], r["kind"],
                         json.dumps(r.get("payload") or {}, ensure_ascii=False), _now()])
            n += 1
    return n


def log_run(strategy: str, date: str, verdict: str, args: dict, summary: dict,
            seconds: float, replace: bool = True) -> None:
    """记一条运行事件（同日同账本缺省**覆盖**：重跑幂等）。

    `replace=False` ⇒ **追加**（C3：单账本失败的事件不许把当天已成功的记录顶掉）。
    """
    d = date.replace("-", "")
    d = f"{d[:4]}-{d[4:6]}-{d[6:8]}"
    with _LOCK, connect() as con:
        if replace:
            con.execute("DELETE FROM runs WHERE strategy=? AND date=CAST(? AS DATE)", [strategy, d])
        con.execute("INSERT INTO runs VALUES (?,CAST(? AS DATE),?,?,?,?,?)",
                    [strategy, d, verdict, json.dumps(args, ensure_ascii=False),
                     json.dumps(summary, ensure_ascii=False), float(seconds), _now()])


def log_eval(strategy: str, signal_date: str, rows: list[dict]) -> int:
    d = signal_date.replace("-", "")
    d = f"{d[:4]}-{d[4:6]}-{d[6:8]}"
    with _LOCK, connect() as con:
        con.execute("DELETE FROM evals WHERE strategy=? AND signal_date=CAST(? AS DATE)", [strategy, d])
        for r in rows:
            con.execute("INSERT INTO evals VALUES (?,CAST(? AS DATE),?,?,?,?,?,?,?)",
                        [strategy, d, r["ts_code"], r.get("d1"), r.get("d5"), r.get("d20"),
                         r.get("mfe"), r.get("mae"), _now()])
    return len(rows)


def recent_runs(strategy: str | None = None, limit: int = 30) -> list[dict]:
    con = connect(write=False)
    try:
        where, params = ("", []) if not strategy else ("WHERE strategy=?", [strategy])
        rows = con.execute(
            f"SELECT strategy, CAST(date AS VARCHAR), verdict, summary, seconds, "
            f"CAST(created_at AS VARCHAR) FROM runs {where} ORDER BY date DESC, created_at DESC "
            f"LIMIT ?", params + [limit]).fetchall()
        return [{"strategy": r[0], "date": r[1], "verdict": r[2],
                 "summary": json.loads(r[3] or "{}"), "seconds": r[4], "created_at": r[5]}
                for r in rows]
    finally:
        con.close()


def signals_on(strategy: str, date: str) -> list[dict]:
    d = date.replace("-", "")
    d = f"{d[:4]}-{d[4:6]}-{d[6:8]}"
    con = connect(write=False)
    try:
        rows = con.execute(
            "SELECT ts_code, kind, payload FROM signals WHERE strategy=? AND date=CAST(? AS DATE) "
            "ORDER BY kind, ts_code", [strategy, d]).fetchall()
        return [{"ts_code": r[0], "kind": r[1], "payload": json.loads(r[2] or "{}")} for r in rows]
    finally:
        con.close()


def all_signals(strategy: str | None = None, days: int = 90, limit: int = 500) -> list[dict]:
    """信号台账（按日期倒序，最多回看 `days` 天）—— **时效判定在 `cli.cmd_signals`**，本函数只取数。

    2026-10-13 加：此前没有"取全部信号"的入口 ⇒ Agent 只能自己翻报告/拼表，
    把历史信号与今日清点并列（老板实测差点照旧信号下单）。
    """
    since = (_dt.date.today() - _dt.timedelta(days=int(days))).strftime("%Y-%m-%d")
    where = ["date >= CAST(? AS DATE)"]
    params: list = [since]
    if strategy:
        where.append("strategy=?")
        params.append(strategy)
    con = connect(write=False)
    try:
        rows = con.execute(
            "SELECT strategy, CAST(date AS VARCHAR), ts_code, kind, payload, CAST(created_at AS VARCHAR) "
            f"FROM signals WHERE {' AND '.join(where)} "
            "ORDER BY date DESC, strategy, kind, ts_code LIMIT ?", params + [int(limit)]).fetchall()
        return [{"strategy": r[0], "date": r[1], "ts_code": r[2], "kind": r[3],
                 "payload": json.loads(r[4] or "{}"), "created_at": r[5]} for r in rows]
    finally:
        con.close()


def fills_since(strategy: str, since: str) -> list[dict]:
    """某账本自 `since`（含）起的成交 —— **判定"这条信号已执行"用**（台账事实，非建议）。"""
    d = str(since).replace("-", "")
    d = f"{d[:4]}-{d[4:6]}-{d[6:8]}"
    con = connect(write=False)
    try:
        rows = con.execute(
            "SELECT ts_code, side, CAST(date AS VARCHAR), qty FROM fills "
            "WHERE strategy=? AND date >= CAST(? AS DATE) ORDER BY date", [strategy, d]).fetchall()
        return [{"ts_code": r[0], "side": r[1], "date": r[2], "qty": r[3]} for r in rows]
    finally:
        con.close()


# ---------------------------------------------------------------- 实时快照台账（二期）

def log_snapshot(strategy: str, date: str, scope: str, n_codes: int, n_missing: int,
                 path: str, sources: dict, partial: bool = False, as_of: str | None = None) -> None:
    d = date.replace("-", "")
    d = f"{d[:4]}-{d[4:6]}-{d[6:8]}"
    with _LOCK, connect() as con:
        con.execute("INSERT INTO snapshots VALUES (?,CAST(? AS DATE),?,?,?,?,?,?,?,?,?)",
                    [strategy, d, _now(), scope, int(n_codes), int(n_missing), path,
                     json.dumps(sources or {}, ensure_ascii=False), _now(),
                     bool(partial), as_of])


def recent_snapshots(strategy: str | None = None, limit: int = 20) -> list:
    con = connect(write=False)
    try:
        where, params = ("", []) if not strategy else ("WHERE strategy=?", [strategy])
        rows = con.execute(
            f"SELECT strategy, CAST(date AS VARCHAR), CAST(ts AS VARCHAR), scope, n_codes, "
            f"n_missing, path FROM snapshots {where} ORDER BY ts DESC LIMIT ?",
            params + [limit]).fetchall()
        return [{"strategy": r[0], "date": r[1], "ts": r[2], "scope": r[3],
                 "n_codes": r[4], "n_missing": r[5], "path": r[6]} for r in rows]
    finally:
        con.close()


# ---------------------------------------------------------------- 更正（撤销误录成交）

def delete_fill(strategy: str, ts_code: str, side: str | None = None, date: str | None = None,
                price: float | None = None, qty: int | None = None, reason: str = "",
                dry_run: bool = True) -> dict:
    """撤销一笔**误录**成交（默认 dry-run；真删要 dry_run=False）。

    为什么必须有：台账是事实，事实会录错（本轮实测：开发期测试成交混进了生产台账）。
    删而不留痕比留错更糟 ⇒ 命中唯一才允许删，删除同时把那一行原样写进 `corrections` 台账。
    返回 {"matched": [...], "deleted": n, "dry_run": bool, "ambiguous": bool}。
    """
    with _LOCK, connect() as con:
        wheres, params = ["strategy=?"], [strategy]
        if ts_code:
            wheres.append("ts_code=?"); params.append(ts_code)
        if side:
            wheres.append("side=?"); params.append(side.lower())
        if date:
            d = date.replace("-", ""); d = f"{d[:4]}-{d[4:6]}-{d[6:8]}"
            wheres.append("date=CAST(? AS DATE)"); params.append(d)
        if price is not None:
            wheres.append("abs(price-?)<1e-9"); params.append(float(price))
        if qty is not None:
            wheres.append("qty=?"); params.append(int(qty))
        sql = "SELECT ts_code, side, CAST(date AS VARCHAR), price, qty, fee, note, CAST(created_at AS VARCHAR) " \
              "FROM fills WHERE " + " AND ".join(wheres) + " ORDER BY created_at"
        rows = con.execute(sql, params).fetchall()
        matched = [{"ts_code": r[0], "side": r[1], "date": r[2], "price": float(r[3]),
                    "qty": int(r[4]), "fee": float(r[5]), "note": r[6], "created_at": r[7]} for r in rows]
        if len(matched) != 1 or dry_run:
            return {"matched": matched, "deleted": 0, "dry_run": bool(dry_run),
                    "ambiguous": len(matched) != 1, "blocked": None}
        m = matched[0]
        # 🔴 LV-01（2026-10-11 全项目深度review，high）：真删之前**先验下游** ——
        # 修复前先 DELETE 后（cli）才算 positions，若后续已有同代码卖单引用这笔买单，
        # 删除后净持仓变负，台账先变坏账才被人看见。现口径：把这笔成交从序列里
        # 拿掉后按日期重放净持仓，任一时点 <0 ⇒ 拒绝删除（rc=1 rejected），台账不动。
        rows2 = con.execute(
            "SELECT side, CAST(date AS VARCHAR), qty, CAST(created_at AS VARCHAR) FROM fills "
            "WHERE strategy=? AND ts_code=? ORDER BY date, created_at",
            [strategy, m["ts_code"]]).fetchall()
        seq = [r for r in rows2
               if not (r[0] == m["side"] and r[1] == m["date"] and int(r[2]) == m["qty"]
                       and r[3] == m["created_at"])]
        net, blocked = 0, None
        for r in seq:
            net += int(r[2]) if r[0] == "buy" else -int(r[2])
            if net < 0:
                blocked = f"删除后 {r[1]} 的 {r[0]} {r[2]} 股将使 {m['ts_code']} 净持仓变 {net}"
                break
        if blocked:
            return {"matched": matched, "deleted": 0, "dry_run": False,
                    "ambiguous": False, "blocked": blocked}
        con.execute("DELETE FROM fills WHERE strategy=? AND ts_code=? AND side=? "
                    "AND date=CAST(? AS DATE) AND abs(price-?)<1e-9 AND qty=? AND CAST(created_at AS VARCHAR)=?",
                    [strategy, m["ts_code"], m["side"], m["date"], m["price"], m["qty"], m["created_at"]])
        con.execute("INSERT INTO corrections VALUES (?,?,?,CAST(? AS DATE),?,?,?,?,?,?,?)",
                    [strategy, m["ts_code"], m["side"], m["date"], m["price"], m["qty"], m["fee"],
                     m["note"], reason, m["created_at"], _now()])
        return {"matched": matched, "deleted": 1, "dry_run": False, "ambiguous": False,
                "blocked": None}


def corrections(strategy: str | None = None, limit: int = 50) -> list:
    con = connect(write=False)
    try:
        where, params = ("", []) if not strategy else ("WHERE strategy=?", [strategy])
        rows = con.execute(
            f"SELECT strategy, ts_code, side, CAST(date AS VARCHAR), price, qty, note, reason, "
            f"CAST(deleted_at AS VARCHAR) FROM corrections {where} ORDER BY deleted_at DESC LIMIT ?",
            params + [limit]).fetchall()
        return [{"strategy": r[0], "ts_code": r[1], "side": r[2], "date": r[3], "price": float(r[4]),
                 "qty": int(r[5]), "note": r[6], "reason": r[7], "deleted_at": r[8]} for r in rows]
    finally:
        con.close()