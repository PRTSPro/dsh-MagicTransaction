# -*- coding: utf-8 -*-
r"""test_position_margin_consistency.py —— `equity.margin_used` vs `Σ positions.margin`
必须对得上（DEF-20261103-23，2026-11-05）。

跑法：`%PY% apps\live_crypto\tests\test_position_margin_consistency.py`

## 这条缺陷的两个独立成因（都在本文件里钉住）

| # | 成因 | 现象（改前实测） | 修法 |
|:--|:--|:--|:--|
| ① | 早退/心跳路径 `magic._st_snapshot()` 显式传 `positions=[]`，却传真实 `margin_used` | 后修期 **580/724** 个 ts 有占用、持仓 **0 行** | 心跳也写持仓行（`/fapi/v2/account` 响应自带 `positions[]`，**零额外请求**） |
| ② | `positions.margin` 用的是 "开仓锁定量" `|amt|×entry/lev`，而账户级 `totalPositionInitialMargin` 是 **`Σ|notional|/lev`（按标记价）** | 有持仓行的 1,010 个 ts 里只有 **50** 个落在 ±0.01 | `margin` 改交易所同口径；旧口径留 `margin_entry` + `margin_basis` 标记 |

## 判据（每条都能变红 —— 变红方式写在各条注释里）

| # | 判据 |
|:-:|:--|
| T1 | 真实 `account.positions` 行 ⇒ `margin` = `positionInitialMargin`，且 `Σ` 与 `totalPositionInitialMargin` **逐位相等** |
| T1b | `/fapi/v2/positionRisk` 行（`positionInitialMargin=None`）⇒ 必须走 `|notional|/lev`，**不许**是 entry 档 |
| T2 | `positions_from_account()`：过滤 0 仓、`mark_price` 由 `notional/amt` 推出、**没有 `positions` 键 ⇒ `None`**（不许当"没持仓"） |
| T3 | `magic._st_snapshot()` 端到端：账户有仓 ⇒ 台账写 1 条 equity + **1 行 positions**，且判据绿 |
| T3b | 反向钉子：同输入但持仓行给空（= 修前的实现）⇒ 判据**必红**、台账 0 行持仓 |
| T4 | `margin_aggregate_judge()`：`margin_used>0` + 空行 ⇒ 红且 note 点明"0 行"；两侧一致 ⇒ 绿 |
| T5 | 判据不通过时 `snapshot_account()` 往 `risk_events` 落 `MARGIN_AGG_MISMATCH`；通过时不落 |
| T6 | 老库（`positions` 只有 8 列）打开后自动补 `margin_basis`/`margin_entry`，且写入不错位 |
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "apps"))
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:                                              # pragma: no cover
    pass

import duckdb                                                  # noqa: E402

from live_crypto import ledger as L                            # noqa: E402
from live_crypto import magic as M                             # noqa: E402

PASS = FAIL = 0


def ok(name: str, cond: bool, detail: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}  {detail}")


def _tmpdir() -> Path:
    return Path(tempfile.mkdtemp(prefix="adata_margin_"))


# ── 真实夹具（2026-11-05 实测 `/fapi/v2/account`，单次响应的自洽子集）──────────
#: `/fapi/v2/account.positions[]` 里**唯一非零**那一行（逐仓 STXUSDT 空头）。
ACC_POS = {
    "symbol": "STXUSDT", "initialMargin": "276.30170553", "maintMargin": "8.28905100",
    "unrealizedProfit": "-34.60303905", "positionInitialMargin": "276.30170553",
    "openOrderInitialMargin": "0", "leverage": "3", "isolated": True,
    "entryPrice": "0.3443008529606", "positionSide": "BOTH",
    "positionAmt": "-2307", "notional": "-828.90510000",
    "isolatedWallet": "267.31102901",
}
#: 同一次响应里的账户级合计（= Σ positions[].positionInitialMargin，实测逐位相等）。
ACC_TOTAL_POS_IM = "276.30170553"
#: `/fapi/v2/positionRisk` 的同刻行：**`positionInitialMargin` 是 null**（逐仓也 null）。
RISK_POS = {
    "symbol": "STXUSDT", "positionAmt": "-2307", "entryPrice": "0.3443008529606",
    "markPrice": "0.3592990000", "leverage": "3", "marginType": "isolated",
    "positionInitialMargin": None, "openOrderInitialMargin": None,
    "isolatedWallet": "267.31102901", "unRealizedProfit": "-34.60303905",
    "notional": "-828.90510000", "liquidationPrice": "0.45561425",
}


class FakeClient:
    """只读假客户端：`account()` 返回账户响应，`position_risk()` 返回逐仓持仓行。"""

    def __init__(self, account: dict, risk: list | None = None) -> None:
        self._acc = account
        self._risk = risk if risk is not None else [dict(RISK_POS)]
        self.account_calls = 0
        self.risk_calls = 0

    def account(self) -> dict:
        self.account_calls += 1
        return self._acc

    def position_risk(self, symbol: str | None = None) -> list:
        self.risk_calls += 1
        return self._risk


def _acc(equity: float = 5139.95894231, wallet: float = 5169.69393452,
         available: float = 4902.38290551, unrealized: float = -29.73499221,
         total_pos_im: str = ACC_TOTAL_POS_IM, positions: list | None = None) -> dict:
    return {"totalWalletBalance": f"{wallet:.8f}",
            "totalMarginBalance": f"{equity:.8f}",
            "totalUnrealizedProfit": f"{unrealized:.8f}",
            "totalPositionInitialMargin": total_pos_im,
            "totalOpenOrderInitialMargin": "0.00000000",
            "availableBalance": f"{available:.8f}",
            "totalCrossWalletBalance": f"{available:.8f}",
            "positions": [dict(p) for p in ([ACC_POS] if positions is None else positions)]}


# ────────────────────────────────────────────── T1 / T1b：口径
def t_margin_basis() -> None:
    print("\n== T1 交易所同口径：account.positions 行 / positionRisk 行 ==")
    m, basis = L.margin_of_position(M._pos_row(ACC_POS))
    ok("T1 account.positions ⇒ margin = positionInitialMargin（276.30170553）",
       abs(m - 276.30170553) < 1e-8, (m, basis))
    ok("T1 口径标记 = exchange（有交易所原值就不许自己算）", basis == "exchange", basis)

    # 🔴 变红方式：把 `margin_of_position()` 的第 1 档删掉（不看 positionInitialMargin）
    #    ⇒ 会落到 notional_over_lev = 276.3017（还过），但若连第 2 档也删 ⇒ 落到 entry 档 264.77 ⇒ 红。
    m2, basis2 = L.margin_of_position(M._pos_row(RISK_POS))
    ok("T1b positionRisk 行（positionInitialMargin=null）⇒ 走 |notional|/lev（276.3017），"
       "不是 0、也不是 entry 档 264.77",
       abs(m2 - 828.9051 / 3) < 1e-6, (m2, basis2))
    ok("T1b 口径标记 = notional_over_lev", basis2 == "notional_over_lev", basis2)
    ok("T1b 反向钉子：entry 档（264.767）**绝不许**被当成占用量",
       abs(m2 - 264.7673559) > 1.0, m2)

    # Σ 明细 == 账户级（同一次响应 ⇒ 逐位）
    acc = _acc()
    rows = [M._pos_row(p) for p in acc["positions"] if M._amt(p) != 0]
    judge = L.margin_aggregate_judge(float(acc["totalPositionInitialMargin"]), rows)
    ok("T1 Σ positions.margin 与 totalPositionInitialMargin 逐位相等（diff == 0）",
       judge["ok"] and judge["diff"] == 0.0, judge)

    # 旧口径必须还在（复盘/回测对照用），且**不等于**占用量（否则又混淆两档）
    ok("T1 margin_entry 仍是开仓锁定量 264.7674（≠ 占用量 276.30）",
       abs(L.margin_entry_of(M._pos_row(ACC_POS)) - 264.7673559) < 1e-6,
       L.margin_entry_of(M._pos_row(ACC_POS)))


# ────────────────────────────────────────────── T2：响应解析
def t_positions_from_account() -> None:
    print("\n== T2 positions_from_account()：过滤/推导/缺失 ==")
    acc = _acc(positions=[dict(ACC_POS),
                          {"symbol": "BTCUSDT", "positionAmt": "0",
                           "entryPrice": "0", "notional": "0.00000000",
                           "leverage": "5", "positionInitialMargin": "0.00000000"}])
    rows = M.positions_from_account(acc)
    ok("T2 只留 positionAmt != 0 的行（744 行里只有 1 行有仓）",
       rows is not None and len(rows) == 1 and rows[0]["symbol"] == "STXUSDT", rows)
    # 🔴 变红方式：删掉 `_pos_row()` 里 notional/amt 推 mark 的那段 ⇒ mark_price 变 None
    ok("T2 mark_price 由 |notional|/|amt| 推出（account 响应没有 markPrice）",
       rows is not None and abs(float(rows[0]["mark_price"]) - 828.9051 / 2307) < 1e-9,
       None if rows is None else rows[0]["mark_price"])

    # 🔴 **关键**：没有 positions 键 ⇒ None（"没拿到" ≠ "没持仓"）
    no_pos = {"totalWalletBalance": "5000", "totalMarginBalance": "5000",
              "totalUnrealizedProfit": "0", "totalPositionInitialMargin": "0",
              "availableBalance": "5000"}
    ok("T2 响应里没有 positions[] ⇒ None（调用方必须显式退回并留痕）",
       M.positions_from_account(no_pos) is None, M.positions_from_account(no_pos))
    ok("T2 空 positions[] ⇒ []（这是真的没持仓，与 None 区分开）",
       M.positions_from_account({**no_pos, "positions": []}) == [],
       M.positions_from_account({**no_pos, "positions": []}))


# ────────────────────────────────────────────── T3 / T3b：心跳路径
def t_heartbeat_snapshot() -> None:
    print("\n== T3 magic._st_snapshot()：早退轮也必须写持仓行 ==")
    d = _tmpdir()
    old = os.environ.get("ADATA_STATE_DIR")
    os.environ["ADATA_STATE_DIR"] = str(d)
    try:
        cli = FakeClient(_acc())
        M._st_snapshot(cli)
        con = duckdb.connect(str(d / "ledger.duckdb"), read_only=True)
        try:
            n_eq = con.execute("SELECT count(*) FROM equity").fetchone()[0]
            n_pos = con.execute("SELECT count(*) FROM positions").fetchone()[0]
            row = con.execute("SELECT margin_used FROM equity").fetchone()
            s = con.execute("SELECT sum(margin) FROM positions").fetchone()[0]
        finally:
            con.close()
        ok("T3 心跳写了 1 条 equity", n_eq == 1, n_eq)
        # 🔴 变红方式：把 `_st_snapshot()` 里 `positions=pos` 改回 `positions=[]`
        ok("T3 **心跳同时写 1 行持仓**（修前是 0 行 ⇒ 这就是 580/724 个空快照的成因）",
           n_pos == 1, n_pos)
        ok("T3 账户级占用 == Σ 持仓行（±0.01）",
           row is not None and s is not None and abs(float(s) - float(row[0])) <= 0.01,
           (row, s))
        ok("T3 一次 account() 就够（不额外打 positionRisk）",
           cli.account_calls == 1 and cli.risk_calls == 0,
           (cli.account_calls, cli.risk_calls))

        # T3b 反向钉子：同样输入但持仓丢失（= 修前的行为）⇒ 判据必须红
        d2 = _tmpdir()
        os.environ["ADATA_STATE_DIR"] = str(d2)
        led = L.Ledger(d2 / "ledger.duckdb")
        led.snapshot_account(equity=5139.95894231, wallet=5169.69393452,
                             available=4902.38290551, unrealized=-29.73499221,
                             margin_used=276.30170553, positions=[])
        con = duckdb.connect(str(d2 / "ledger.duckdb"), read_only=True)
        try:
            n_pos2 = con.execute("SELECT count(*) FROM positions").fetchone()[0]
            codes = [r[0] for r in con.execute("SELECT code FROM risk_events").fetchall()]
        finally:
            con.close()
        ok("T3b 反向：持仓行 0 行时**判据必红**（risk_events 里有 MARGIN_AGG_MISMATCH）",
           n_pos2 == 0 and "MARGIN_AGG_MISMATCH" in codes, (n_pos2, codes))
    finally:
        if old is None:
            os.environ.pop("ADATA_STATE_DIR", None)
        else:
            os.environ["ADATA_STATE_DIR"] = old


# ────────────────────────────────────────────── T4 / T5：判据本体
def t_judge() -> None:
    print("\n== T4/T5 判据本体 + risk_events 留痕 ==")
    j = L.margin_aggregate_judge(276.30170553, [])
    ok("T4 账户级占用 > 0 且持仓行 0 行 ⇒ 判红", j["ok"] is False, j)
    ok("T4 note 点明『0 行』（不是含糊的价差）", "0 行" in j["note"], j["note"])
    j2 = L.margin_aggregate_judge(0.0, [])
    ok("T4 两侧都空 ⇒ 判绿（没持仓也没占用，合法）", j2["ok"] is True, j2)
    j3 = L.margin_aggregate_judge(276.30170553,
                                  [M._pos_row(ACC_POS)])
    ok("T4 两侧一致 ⇒ 判绿", j3["ok"] is True, j3)
    j4 = L.margin_aggregate_judge(300.0, [M._pos_row(ACC_POS)])
    ok("T4 差 23.7（远大于 0.01）⇒ 判红（真错抓得住）", j4["ok"] is False, j4)

    d = _tmpdir()
    led = L.Ledger(d / "ledger.duckdb")
    led.snapshot_account(equity=5139.95894231, wallet=5169.69393452,
                         available=4902.38290551, unrealized=-29.73499221,
                         margin_used=276.30170553,
                         positions=[M._pos_row(ACC_POS)])
    con = duckdb.connect(str(d / "ledger.duckdb"), read_only=True)
    try:
        n_risk = con.execute("SELECT count(*) FROM risk_events").fetchone()[0]
    finally:
        con.close()
    ok("T5 判据通过时**不写** risk_events（不制造噪声）", n_risk == 0, n_risk)


# ────────────────────────────────────────────── T6：老库迁移
def t_migration() -> None:
    print("\n== T6 老库（positions 8 列）自动补列 + 写入不错位 ==")
    d = _tmpdir()
    p = d / "ledger.duckdb"
    con = duckdb.connect(str(p))
    con.execute("CREATE TABLE positions (ts VARCHAR, symbol VARCHAR, amt DOUBLE, "
                "entry_price DOUBLE, mark_price DOUBLE, unrealized DOUBLE, "
                "leverage DOUBLE, margin DOUBLE)")
    con.execute("INSERT INTO positions VALUES ('2026-11-04T00:00:00','OLDUSDT',1,1,1,0,1,0.5)")
    con.close()
    led = L.Ledger(p)
    led.snapshot_account(equity=1000.0, wallet=1000.0, available=900.0, unrealized=0.0,
                         margin_used=276.30170553, positions=[M._pos_row(ACC_POS)])
    con = duckdb.connect(str(p), read_only=True)
    try:
        cols = [r[0] for r in con.execute("DESCRIBE positions").fetchall()]
        new_row = con.execute(
            "SELECT margin, margin_basis, margin_entry FROM positions "
            "WHERE symbol = 'STXUSDT'").fetchone()
        old_row = con.execute(
            "SELECT margin, margin_basis FROM positions WHERE symbol = 'OLDUSDT'").fetchone()
    finally:
        con.close()
    ok("T6 自动补出 margin_basis / margin_entry 两列",
       "margin_basis" in cols and "margin_entry" in cols, cols)
    ok("T6 新行：margin=margin_used、basis=exchange、entry 档另存",
       new_row is not None and abs(float(new_row[0]) - 276.30170553) < 1e-8
       and new_row[1] == "exchange" and abs(float(new_row[2]) - 264.7673559) < 1e-6,
       new_row)
    ok("T6 老行不被改写（历史是事实；新列留空）",
       old_row is not None and abs(float(old_row[0]) - 0.5) < 1e-9
       and old_row[1] is None, old_row)


def main() -> int:
    t0 = time.time()
    t_margin_basis()
    t_positions_from_account()
    t_heartbeat_snapshot()
    t_judge()
    t_migration()
    print(f"\n=== {PASS} PASS / {FAIL} FAIL ===  ({time.time() - t0:.1f}s)")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
