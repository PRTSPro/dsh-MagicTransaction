# -*- coding: utf-8 -*-
r"""ledger.py —— 加密实盘台账（DuckDB）。**订单=意向、成交=事实、对账=裁决**。

## 为什么台账必须存在（而不是"每次问交易所就行"）

交易所是**事实来源**，但它只给"现在"，不给"过程"：
* 我们下过哪些**意向**、哪些被风控拒了、哪些重试过 —— 交易所都没有；
* `userTrades` 的响应里**没有 clientOrderId**（2026-10-23 实测）⇒ 不存 `orderId` 就无法把
  成交对回我们的单；只按 (symbol, side, qty, price) 模糊配对会误配；
* 14 天晋级判据要的是"**逐日对账零异常**"—— 没有本地台账就没有"逐日"这一半。

## 表结构（DuckDB 限制：无 PRIMARY KEY/UNIQUE ⇒ 唯一性上移应用层）

| 表 | 语义 | 幂等载体 |
|:--|:--|:--|
| `orders` | 下单意向 + 交易所返回状态 | `client_order_id`（应用层 NOT EXISTS 去重） |
| `fills` | 成交（以交易所 userTrades 为准） | `trade_id`（交易所侧唯一） |
| `positions` | 持仓快照（每次对账写一份，保留历史） | `(ts, symbol)` |
| `equity` | 权益曲线（UTC 日切 + 每轮） | `ts` |
| `risk_events` | 风控拒单/急停事件 | 追加 |
| `reconcile` | 对账裁决（zero_anomaly / verdict / 差异数） | `ts` |
| `runs` | 一轮调仓的运行台账 | `(date, strategy)` 先删后写 |

## 写库纪律（项目硬约束 5）

* **禁用 `executemany`**（DuckLake/sqlite 上都慢且可能静默不落库）⇒ 一律批量 `INSERT … SELECT`
  或单条 `INSERT`（本表都是小批量，单条即可，但**必须写后读回核对行数**）。
* 台账是**自己的 sqlite-backed duckdb 文件**（不是 lake），单写者 = 调度器进程。

用法：
    led = Ledger(Path("/state/ledger.duckdb"))
    led.record_intent(cid, symbol, side, qty, price=None, reduce_only=False)
    led.record_order_result(cid, exch_order_id, status, raw)
    led.record_fills([...])
    led.snapshot_account(equity=..., positions=[...])
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path

DDL = (
    """CREATE TABLE IF NOT EXISTS orders (
        client_order_id VARCHAR, exch_order_id BIGINT, symbol VARCHAR, side VARCHAR,
        order_type VARCHAR, qty DOUBLE, price DOUBLE, reduce_only BOOLEAN,
        status VARCHAR, intent_ts VARCHAR, result_ts VARCHAR, raw VARCHAR)""",
    """CREATE TABLE IF NOT EXISTS fills (
        trade_id BIGINT, exch_order_id BIGINT, client_order_id VARCHAR, symbol VARCHAR,
        side VARCHAR, price DOUBLE, qty DOUBLE, quote_qty DOUBLE, fee DOUBLE,
        fee_asset VARCHAR, realized_pnl DOUBLE, is_maker BOOLEAN, ts VARCHAR)""",
    """CREATE TABLE IF NOT EXISTS positions (
        ts VARCHAR, symbol VARCHAR, amt DOUBLE, entry_price DOUBLE, mark_price DOUBLE,
        unrealized DOUBLE, leverage DOUBLE, margin DOUBLE)""",
    """CREATE TABLE IF NOT EXISTS equity (
        ts VARCHAR, equity DOUBLE, wallet DOUBLE, available DOUBLE,
        unrealized DOUBLE, margin_used DOUBLE)""",
    """CREATE TABLE IF NOT EXISTS risk_events (
        ts VARCHAR, code VARCHAR, symbol VARCHAR, side VARCHAR, notional DOUBLE,
        detail VARCHAR)""",
    """CREATE TABLE IF NOT EXISTS reconcile (
        ts VARCHAR, zero_anomaly BOOLEAN, verdict VARCHAR, n_anomalies INTEGER,
        detail VARCHAR)""",
    """CREATE TABLE IF NOT EXISTS runs (
        date VARCHAR, strategy VARCHAR, verdict VARCHAR, summary VARCHAR,
        seconds DOUBLE, ts VARCHAR)""",
)


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _iso_day(d: str) -> str:
    """把 `20261023` / `2026-10-23` 统一成 `2026-10-23`。

    🔴 2026-10-23 实盘踩到：外部传紧凑 `YYYYMMDD`，而 `intent_ts`/`ts` 存的是
    `YYYY-MM-DDTHH:MM:SS` ⇒ 字符串比较永远不成立 ⇒ `day_start_equity` 恒 None
    ⇒ 风控按 fail-closed 停掉全部开仓（**行为对，但根因是日期格式**）。
    """
    d = str(d).strip()
    if len(d) == 8 and d.isdigit():
        return f"{d[:4]}-{d[4:6]}-{d[6:]}"
    return d


@dataclass
class Ledger:
    path: Path

    def __post_init__(self) -> None:
        self.path = Path(self.path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    # -- 连接（每次开、用完关：单写者进程，短事务最稳）--------------------------
    def _con(self):
        import duckdb

        con = duckdb.connect(str(self.path))
        for sql in DDL:
            con.execute(sql)
        return con

    # -- 写入 ------------------------------------------------------------------
    def record_intent(self, client_order_id: str, symbol: str, side: str, qty: float,
                      *, price: float | None = None, order_type: str = "MARKET",
                      reduce_only: bool = False) -> None:
        """记录**意向**（在下单前调用 —— 崩溃后要能回答"我发过没有"）。"""
        con = self._con()
        try:
            exists = con.execute(
                "SELECT count(*) FROM orders WHERE client_order_id = ?",
                [client_order_id]).fetchone()[0]
            if exists:
                return                                  # 幂等：同 cid 不重复记意向
            con.execute(
                "INSERT INTO orders VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                [client_order_id, None, symbol, side, order_type, float(qty),
                 None if price is None else float(price), bool(reduce_only),
                 "INTENT", _now(), None, None])
        finally:
            con.close()

    def record_order_result(self, client_order_id: str, exch_order_id: int | None,
                            status: str, raw: dict | None = None) -> None:
        con = self._con()
        try:
            con.execute(
                "UPDATE orders SET exch_order_id = ?, status = ?, result_ts = ?, raw = ? "
                "WHERE client_order_id = ?",
                [exch_order_id, status, _now(),
                 None if raw is None else json.dumps(raw, ensure_ascii=False)[:4000],
                 client_order_id])
        finally:
            con.close()

    def record_fills(self, fills: list[dict]) -> int:
        """成交写入（按 `trade_id` 去重）。返回**实际新增**行数（调用侧要读回核对）。"""
        if not fills:
            return 0
        con = self._con()
        try:
            before = con.execute("SELECT count(*) FROM fills").fetchone()[0]
            for f in fills:
                con.execute(
                    "INSERT INTO fills SELECT ?,?,?,?,?,?,?,?,?,?,?,?,? WHERE NOT EXISTS "
                    "(SELECT 1 FROM fills WHERE trade_id = ?)",
                    [int(f["trade_id"]), int(f.get("order_id") or 0), f.get("client_order_id"),
                     f["symbol"], f.get("side"), float(f.get("price") or 0),
                     float(f.get("qty") or 0), float(f.get("quote_qty") or 0),
                     float(f.get("fee") or 0), f.get("fee_asset"),
                     float(f.get("realized_pnl") or 0), bool(f.get("is_maker")),
                     str(f.get("ts") or _now()), int(f["trade_id"])])
            after = con.execute("SELECT count(*) FROM fills").fetchone()[0]
            return int(after - before)
        finally:
            con.close()

    def record_risk(self, code: str, symbol: str, side: str, notional: float,
                    detail: dict | str) -> None:
        con = self._con()
        try:
            con.execute("INSERT INTO risk_events VALUES (?,?,?,?,?,?)",
                        [_now(), code, symbol, side, float(notional),
                         detail if isinstance(detail, str)
                         else json.dumps(detail, ensure_ascii=False)[:2000]])
        finally:
            con.close()

    def snapshot_account(self, *, equity: float, wallet: float, available: float,
                         unrealized: float, margin_used: float,
                         positions: list[dict]) -> None:
        ts = _now()
        con = self._con()
        try:
            con.execute("INSERT INTO equity VALUES (?,?,?,?,?,?)",
                        [ts, float(equity), float(wallet), float(available),
                         float(unrealized), float(margin_used)])
            for p in positions:
                con.execute("INSERT INTO positions VALUES (?,?,?,?,?,?,?,?)",
                            [ts, p.get("symbol"), float(p.get("amt") or 0),
                             float(p.get("entry_price") or 0), float(p.get("mark_price") or 0),
                             float(p.get("unrealized") or 0), float(p.get("leverage") or 1),
                             float(p.get("margin") or 0)])
        finally:
            con.close()

    def record_reconcile(self, *, zero_anomaly: bool, verdict: str, n_anomalies: int,
                         detail: dict | str) -> None:
        con = self._con()
        try:
            con.execute("INSERT INTO reconcile VALUES (?,?,?,?,?)",
                        [_now(), bool(zero_anomaly), verdict, int(n_anomalies),
                         detail if isinstance(detail, str)
                         else json.dumps(detail, ensure_ascii=False)[:4000]])
        finally:
            con.close()

    def record_run(self, *, date: str, strategy: str, verdict: str, summary: dict | str,
                   seconds: float) -> None:
        con = self._con()
        try:
            con.execute("DELETE FROM runs WHERE date = ? AND strategy = ?", [date, strategy])
            con.execute("INSERT INTO runs VALUES (?,?,?,?,?,?)",
                        [date, strategy, verdict,
                         summary if isinstance(summary, str)
                         else json.dumps(summary, ensure_ascii=False)[:4000],
                         float(seconds), _now()])
        finally:
            con.close()

    # -- 读取（对账/报告用）----------------------------------------------------
    def recent_orders(self, since_ts: str | None = None) -> list[dict]:
        con = self._con()
        try:
            q = ("SELECT client_order_id, exch_order_id, symbol, side, status, qty, price, "
                 "reduce_only, intent_ts FROM orders")
            args: list = []
            if since_ts:
                q += " WHERE intent_ts >= ?"
                args.append(since_ts)
            cols = ["client_order_id", "exch_order_id", "symbol", "side", "status",
                    "qty", "price", "reduce_only", "intent_ts"]
            return [dict(zip(cols, r)) for r in con.execute(q, args).fetchall()]
        finally:
            con.close()

    def fills_since(self, since_ts: str | None = None) -> list[dict]:
        con = self._con()
        try:
            q = ("SELECT trade_id, exch_order_id, client_order_id, symbol, side, price, qty, "
                 "fee, ts FROM fills")
            args: list = []
            if since_ts:
                q += " WHERE ts >= ?"
                args.append(since_ts)
            cols = ["trade_id", "exch_order_id", "client_order_id", "symbol", "side",
                    "price", "qty", "fee", "ts"]
            return [dict(zip(cols, r)) for r in con.execute(q, args).fetchall()]
        finally:
            con.close()

    def last_equity(self) -> dict | None:
        con = self._con()
        try:
            r = con.execute(
                "SELECT ts, equity, wallet, available, unrealized, margin_used "
                "FROM equity ORDER BY ts DESC LIMIT 1").fetchone()
            if not r:
                return None
            return dict(zip(["ts", "equity", "wallet", "available", "unrealized",
                             "margin_used"], r))
        finally:
            con.close()

    def day_start_equity(self, utc_date: str) -> float | None:
        """当 UTC 日的**首条**权益（风控的日亏基准）。无记录 ⇒ None（风控会 fail-closed 停开仓）。"""
        con = self._con()
        try:
            r = con.execute(
                "SELECT equity FROM equity WHERE ts >= ? ORDER BY ts ASC LIMIT 1",
                [f"{_iso_day(utc_date)}T00:00:00"]).fetchone()
            return None if not r else float(r[0])
        finally:
            con.close()

    def orders_today(self, utc_date: str) -> int:
        con = self._con()
        try:
            return int(con.execute(
                "SELECT count(*) FROM orders WHERE intent_ts >= ? AND status <> 'INTENT'",
                [f"{_iso_day(utc_date)}T00:00:00"]).fetchone()[0])
        finally:
            con.close()

    def stats(self) -> dict:
        con = self._con()
        try:
            return {
                "orders": con.execute("SELECT count(*) FROM orders").fetchone()[0],
                "fills": con.execute("SELECT count(*) FROM fills").fetchone()[0],
                "equity_rows": con.execute("SELECT count(*) FROM equity").fetchone()[0],
                "risk_events": con.execute("SELECT count(*) FROM risk_events").fetchone()[0],
                "reconcile_rows": con.execute("SELECT count(*) FROM reconcile").fetchone()[0],
            }
        finally:
            con.close()


def default_path() -> Path:
    """台账位置：`<state>/ledger.duckdb`（state 缺省 `/state`，本机可用 `ADATA_STATE_DIR` 覆盖）。"""
    st = os.environ.get("ADATA_STATE_DIR") or "/state"
    return Path(st) / "ledger.duckdb"
