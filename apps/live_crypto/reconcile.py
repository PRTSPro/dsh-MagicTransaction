# -*- coding: utf-8 -*-
r"""**对账原语**：本地台账（成交 / 持仓 / 权益）vs 交易所真值，逐笔比对出**结构化差异清单**。

工作区原型：`工作区\加密实盘通道_20261023\`。设计目标只有一句话：
**让"本地记的"和"交易所认的"不一致这件事，变成一个可判红/判绿的布尔**，
而不是"打开两个界面用眼睛比"。

## 0. 为什么对账是实盘的第一等公民（不是附属功能）

老板的验收条件写死了：「**连续 14 天对账零异常**才接真金下单」。所以对账不能是
"事后写个脚本看看"，它必须是**执行层每个交易日必跑、且结果可机读**的判据。
本模块只做**比对**（纯函数，不联网、不写库），取数由调用方决定：

```
本地台账(成交/持仓/权益)  ─┐
                          ├─→ reconcile() ─→ ReconcileReport{zero_anomaly, anomalies[]}
交易所真值(orders/trades/  ─┘
           positions/account)
```

## 1. 六类差异（与任务书一致，一个不多一个不少）

| 类别 | 含义 | 典型成因 |
|:--|:--|:--|
| `MISSING_ORDER` | **缺单**：本地有、交易所有 | 下单请求丢了/本地记了但实际被拒；或漏同步 |
| `EXTRA_ORDER` | **多单**：交易所有、本地无 | 手工在 App 下过单；重试造出第二单（**最危险**） |
| `QTY_MISMATCH` | **数量不符**：同一笔的 qty 不同 | 部分成交未回填；小数精度截断 |
| `PRICE_MISMATCH` | **价格不符**：同一笔的 price 不同 | 滑点/均价 vs 成交价混用；改单未回填 |
| `POSITION_MISMATCH` | **持仓不符**：净持仓（或开仓均价）不同 | 上面四类的累积后果；资金费率/ADL 未记 |
| `EQUITY_MISMATCH` | **权益不符**：钱包/保证金/可用余额不同 | 手续费、资金费、未实现盈亏口径不一致 |

**零异常必须显式**：`report.zero_anomaly is True` + `verdict == "ZERO_ANOMALY"` +
`summary` 里带核对条数 —— 不用"空列表"含糊了事（空列表既可能是"真的没问题"，
也可能是"根本没比"）。

## 2. 字段归一：两侧都过同一个 normalizer

交易所字段是 `clientOrderId/origQty/executedQty/positionAmt/entryPrice`（camelCase 字符串数字），
本地台账大概率是 snake_case。**不归一就会产生假差异**（"价格不符"，其实只是字段名不同）。
因此所有输入都先过 `norm_*()`，支持两种拼写，数字一律 `Decimal`。

## 2b. 🔴 权益维度必须**两侧独立**（DEF-20261031-06，2026-11-01 修）

旧实现的两个「假绿」面，两条都修在这里（都是**判据侧**的结构缺陷，不是调用方笔误）：

1. **权益自比自**：调用方把交易所返回的 `account` 字典**同时**塞进 `local["equity"]` 与
   `exchange["account"]`（`intraday.py::_reconcile` / `tick.py::_reconcile` 的旧写法）⇒
   自己跟自己比 ⇒ 恒等 ⇒ `EQUITY_MISMATCH` **永不命中**。
   ⇒ 本模块现在做**来源判定**：`local["equity"]` 里出现交易所账户原始字段名
   （`EXCHANGE_EQUITY_KEYS`）或显式标 `equity_basis="exchange_copy"` ⇒ 判红（fail-closed）。
   判据一句话：**本地权益必须是"本地流水推导出来的数"，不能是交易所读数的副本**。
   推导入口 = `account.local_equity_snapshot()`（wallet + 未实现盈亏，均来自本地）。
2. **订单维度只比 openOrders**：本系统全是 MARKET 单 ⇒ 永不挂单 ⇒ `checked["orders"]` **恒为 0**，
   订单维度一次都没真正比过。⇒ 现在补一层「**已成交订单 × 交易所成交**」：
   交易所每笔成交的 `orderId` 必须在本地 `orders` 里有一行下单意向，否则判 `EXTRA_ORDER`
   （= 有成交但没有下单记录：手工下单 / 绕过台账的路径 / 台账丢行）。
   另外报告带 `vacuous`（`orders` 与 `trades` 都没比到东西）⇒ `selfcheck` 的 C10 用它判"判据空转"。

## 3. 刻意**不**比的东西（写清边界，避免"以为查了其实没查"）

1. **已结束订单（FILLED/CANCELED/EXPIRED）不在 orders 维度的「挂单集合」里比**：
   官方 `GET /fapi/v1/openOrders` 只给"当前挂单"，历史单要去 `allOrders`（仅保留近 7 天）。
   拿 open 集合去比全量本地订单，会把每笔已成交单都报成"缺单"（**假绿的反面：假红**）。
   ⇒ 挂单集合只比**未结束**的一批；已成交的部分改按 ②b 的「成交反查下单意向」兜住
   （用 `userTrades` 自带的 `orderId`，不需要 `allOrders` 的 7 天保留窗口）。
2. **成交（trades）用 `orderId` + 成交 `id` 配对**：官方 `userTrades` 响应里**没有**
   `clientOrderId`（只有 `orderId`/`id`/`price`/`qty`/`time`…，2026-10-23 抄录），
   所以本地台账必须**存下 `orderId`** 才能逐笔对；存不下的只能按 (symbol, side, price, qty)
   配对，遇到同价同量多笔会合并计数（`paired_by="composite"` 会在报告里标出来）。
3. **资金费用（funding fee）不从 trades 推断**：它在 `income` 流里（`/fapi/v1/income`，
   `incomeType=FUNDING_FEE`），本原型未实现 ⇒ 权益差异里若出现"正好是 8 小时一次的金额"，
   先怀疑资金费没入账，而不是去改对账阈值。
4. **不做跨日累计**：`equity` 比的是**同一时刻**的快照；本地快照与交易所快照时间差 > 5s 时
   会给出 `stale_equity_snapshot` 提示（未实现盈亏变动会造成假差异）。
5. **不猜**：任何一侧缺字段 ⇒ 该条记 `note="无法比对：缺字段 X"` 并**计入 anomalies**
   （fail-closed：宁可判红让人看，也不静默放过）。

## 4. 容差（默认全 0，可显式放宽 —— 但放宽要留痕）

价格/数量默认**严格相等**（交易所返回的是字符串定点数，`Decimal` 精确比较没有浮点问题）。
权益默认容差 `0.01 USDT`（交易所同一字段在不同端点间偶有 1e-8 级差异）。
`Tolerances.to_dict()` 会进报告 —— 改容差必须能从报告里看出来。
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:                                   # pragma: no cover
    pass

#: 六类差异（顺序 = 报告里的展示顺序 = 严重度从高到低）
KIND_MISSING_ORDER = "MISSING_ORDER"
KIND_EXTRA_ORDER = "EXTRA_ORDER"
KIND_QTY_MISMATCH = "QTY_MISMATCH"
KIND_PRICE_MISMATCH = "PRICE_MISMATCH"
KIND_POSITION_MISMATCH = "POSITION_MISMATCH"
KIND_EQUITY_MISMATCH = "EQUITY_MISMATCH"
KINDS: tuple[str, ...] = (KIND_MISSING_ORDER, KIND_EXTRA_ORDER, KIND_QTY_MISMATCH,
                          KIND_PRICE_MISMATCH, KIND_POSITION_MISMATCH, KIND_EQUITY_MISMATCH)

#: 交易所"未结束"状态（只有这些才参与 orders 维度的**挂单集合**比对，见模块头 §3.1）
OPEN_STATUSES = frozenset({"NEW", "PARTIALLY_FILLED", "PENDING_NEW"})

#: 已成交状态（参与 orders 维度的**成交反查**，见模块头 §2b.2）
FILLED_STATUSES = frozenset({"FILLED", "PARTIALLY_FILLED"})

#: 交易所 `/fapi/v2/account` 的原始字段名。**出现在 `local["equity"]` 里 = 把交易所读数
#: 当本地真值**（自比自）⇒ 权益维度判红。见模块头 §2b.1。
EXCHANGE_EQUITY_KEYS: tuple[str, ...] = (
    "totalWalletBalance", "totalMarginBalance", "totalUnrealizedProfit",
    "totalPositionInitialMargin", "availableBalance", "maxWithdrawAmount",
)

#: 权益来源标记的合法取值（本地推导）；不在这两个集合里的显式值一律按"不可信"判红。
EQUITY_BASIS_LEDGER = "ledger"
EQUITY_BASIS_EXCHANGE_COPY = "exchange_copy"
EQUITY_BASIS_UNKNOWN = "unknown"

#: 权益字段（本地 ↔ 交易所 account 字段）
EQUITY_FIELDS: tuple[tuple[str, str], ...] = (
    ("total_wallet_balance", "totalWalletBalance"),
    ("total_margin_balance", "totalMarginBalance"),
    ("available_balance", "availableBalance"),
)


# ---------------------------------------------------------------- 归一

def _dec(v: Any) -> Decimal | None:
    """任何数字表示 → `Decimal`；空/不可解析 ⇒ `None`（调用方按"缺字段"处理）。

    🔴 **float 先按「有效数字 15 位」规范化**（2026-11-04，DEF-20261103-22 ②）：
    `str(2153.2000000000003)` 会把 Python 的 **double 累加残差**当成小数写进 `Decimal`
    ⇒ 与交易所的 `"2153.2"` 精确比较（容差 `position_qty_abs=0`）必然判红，
    实测就是 `POSITION_MISMATCH CRVUSDT/BOTH delta=3E-13` ——
    **不是持仓差，是两个表示法之差**（本地按 fills 用 float 累加、交易所返回十进制字符串）。

    为什么是 **15 位有效数字**而不是"保留 12 位小数"：
    double 的十进制精度就是 ~15~17 位有效数字 ⇒ 第 16 位起是**表示噪声**。
    固定小数位会**误伤高精度价格**——实测 `entry_price=0.2608392685494`（13 位小数）
    被"12 位小数量化"截成 `0.260839268549` ⇒ **反而新造出** `entryPrice delta=-4E-13`
    （2026-11-04 复算时抓到的自造 bug）。按有效数字规范化则两边都对：
    `2153.2000000000003 → 2153.2`（去噪声）、`0.2608392685494`（原样保留）。

    为什么这不算"放宽阈值"：被吃掉的是 ≤1 ulp 的表示噪声（2153 量级下 ulp≈4.5e-13），
    而真实持仓差最小 1e-6 级；**任何可表示的差异照旧判红**
    （判据 `test_recon_judge_fixes` F2/F3/F3b）。
    `Decimal` 输入（台账用精确十进制算出来的）**不规范化**，逐位比。
    """
    if v is None or v == "":
        return None
    if isinstance(v, Decimal):
        return v
    if isinstance(v, float):
        # NaN / ±inf 不能参与比较 ⇒ 按"缺字段"处理（原实现会造出 Decimal('NaN')，
        # 比较时抛 InvalidOperation 或给出无意义 delta）
        if v != v or v in (float("inf"), float("-inf")):
            return None
        try:
            return Decimal(f"{v:.15g}")      # 15 位有效数字 = double 的有效精度
        except (InvalidOperation, ValueError):
            return None
    try:
        return Decimal(str(v))
    except (InvalidOperation, ValueError):
        return None


def _pick(d: Mapping[str, Any], keys: Iterable[str]) -> Any:
    for k in keys:
        if k in d and d[k] is not None and d[k] != "":
            return d[k]
    return None


def norm_order(o: Mapping[str, Any]) -> dict:
    """订单 → 统一结构（两侧同一套键；同时保留 `raw` 便于追证）。"""
    return {
        "client_order_id": _pick(o, ("client_order_id", "clientOrderId", "cid", "origClientOrderId")),
        # 🔴 2026-11-01 实测修（DEF-20261101-07 的**真根因**）：台账 `orders` 表的列名是
        #    **`exch_order_id`**（见 `ledger.py` 的 DDL），而这里只认
        #    `exchange_order_id` / `orderId` / `order_id` ⇒ 取出来恒为 None ⇒ `l_order_oids`
        #    变空集 ⇒ **每一笔成交都被判「交易所有、本地无下单意向」**。实测：12 笔
        #    EXTRA_ORDER 全是引擎自己下的单（436167125=LDO BUY、270471664=OGN BUY、
        #    326458023=RUNE 平仓…），而 DEF-20261101-07 据此推的「台账上线前手工成交」
        #    结论**被这个 bug 误导了**。
        "exchange_order_id": _pick(o, ("exch_order_id", "exchange_order_id", "orderId", "order_id")),
        "symbol": _pick(o, ("symbol",)),
        "side": (_pick(o, ("side",)) or "").upper() or None,
        "type": (_pick(o, ("type", "origType")) or "").upper() or None,
        "status": (_pick(o, ("status",)) or "").upper() or None,
        "qty": _dec(_pick(o, ("qty", "origQty", "quantity"))),
        "price": _dec(_pick(o, ("price",))),
        "filled_qty": _dec(_pick(o, ("filled_qty", "executedQty", "cumQty"))),
        "avg_price": _dec(_pick(o, ("avg_price", "avgPrice"))),
        "reduce_only": _pick(o, ("reduce_only", "reduceOnly")),
        "position_side": (_pick(o, ("position_side", "positionSide")) or None),
        "update_ms": _pick(o, ("update_ms", "updateTime", "time")),
        "raw": dict(o),
    }


def norm_trade(t: Mapping[str, Any]) -> dict:
    """成交 → 统一结构（官方 userTrades 字段见模块头 §3.2）。"""
    return {
        "trade_id": _pick(t, ("trade_id", "id")),
        "exchange_order_id": _pick(t, ("exch_order_id", "exchange_order_id", "orderId", "order_id")),
        "client_order_id": _pick(t, ("client_order_id", "clientOrderId", "cid")),
        "symbol": _pick(t, ("symbol",)),
        "side": (_pick(t, ("side",)) or "").upper() or None,
        "position_side": (_pick(t, ("position_side", "positionSide")) or None),
        "qty": _dec(_pick(t, ("qty", "quantity"))),
        "price": _dec(_pick(t, ("price",))),
        "commission": _dec(_pick(t, ("commission",))),
        "commission_asset": _pick(t, ("commission_asset", "commissionAsset")),
        "realized_pnl": _dec(_pick(t, ("realized_pnl", "realizedPnl"))),
        "time_ms": _pick(t, ("time_ms", "time")),
        "raw": dict(t),
    }


def norm_position(p: Mapping[str, Any]) -> dict:
    return {
        "symbol": _pick(p, ("symbol",)),
        "position_side": (_pick(p, ("position_side", "positionSide")) or "BOTH"),
        "qty": _dec(_pick(p, ("qty", "positionAmt", "position_amt"))),
        "entry_price": _dec(_pick(p, ("entry_price", "entryPrice"))),
        "mark_price": _dec(_pick(p, ("mark_price", "markPrice"))),
        "leverage": _dec(_pick(p, ("leverage",))),
        "raw": dict(p),
    }


def norm_equity(e: Mapping[str, Any]) -> dict:
    """权益：本地可用 snake_case，也可直接塞交易所 account 原始 dict（camelCase）。"""
    out: dict[str, Decimal | None] = {}
    for snake, camel in EQUITY_FIELDS:
        out[snake] = _dec(_pick(e, (snake, camel)))
    out["as_of_ms"] = _pick(e, ("as_of_ms", "updateTime"))
    return out


# ---------------------------------------------------------------- 数据结构

@dataclass
class Tolerances:
    qty_abs: Decimal = Decimal("0")
    price_abs: Decimal = Decimal("0")
    position_qty_abs: Decimal = Decimal("0")
    position_price_abs: Decimal = Decimal("0")
    #: 权益容差（`total_wallet_balance` / `total_margin_balance`）。
    #: 🔴 **2026-11-04 老板批 A：0.01 → 0.20**（依据见 `.agents/docs/history/域演进与审查记录.md`
    #: 「实盘对账容差」条）：本地推导与交易所的**已知残差**是 **+0.16246**（= 本地 `fills` 的
    #: realized/手续费 与交易所 `income` 的小差），0.01 会把它当异常、每条权益都恒红。
    #: 0.20 抓得住的真实错误：实测"漏一笔成交"（CRVUSDT 那笔 32.35 USDT）⇒ delta ≈ 32 ⇒ 判红。
    equity_abs: Decimal = Decimal("0.20")
    #: `available_balance` 的**独立**容差。
    #: 🔴 为什么它不能用 `equity_abs`（2026-11-04 实测，DEF-20261103-22 §11）：
    #: `available` 是**派生量**（`totalMarginBalance − totalPositionInitialMargin`），而交易所这三个
    #: 字段**经常互相不自洽**：台账 12,629 行里 3,343 行（26%）`equity−available−margin_used ≠ 0`，
    #: 分布 p50=0.21 / p90=0.92 / **p99=2.08 / max=10.44**（随持仓名义变大）。且该残差与价格变动
    #: **不相关**（ρ≈−0.01）⇒ 本地无论如何都对不齐，**不是我们的记账错**。
    #: 20 ≈ 2 × 历史最大噪声（10.44），同时远小于"漏一笔成交"的量级（实测 32.35）。
    #:
    #: 🔴🔴 **2026-11-05 复核：逐仓账户下这个字段本地根本推不出来（上面那套"噪声"解释只说对了全仓那一半）**
    #:
    #: 交易所实测恒等式（2026-11-05 容器内只读，三次采样 bit 级一致）：
    #:
    #:     availableBalance == totalCrossWalletBalance == totalWalletBalance − Σ isolatedWallet
    #:
    #: （实测：5169.69393452 − 267.31102901 = 4902.38290551，逐位相等）。
    #: 而本地那一侧算的是 `equity − margin_used`，那是币安**全仓**口径（`equity − totalInitialMargin`）。
    #: 两者之差 = `totalPositionInitialMargin − Σ isolatedWallet − unrealized`
    #: （实测 274.679 − 267.311 + 29.735 = **37.103**，与对账报的 delta 逐位吻合）。
    #:
    #: * **全仓**（2026-10-24~11-04 的 10,147 行）：8,494 行 |残差| ≤ 0.01 ⇒ 本地式子成立；
    #: * **逐仓**（2026-11-04T16:47 起，`isolated_all=true`）：|残差| **35~46**，且随价格漂移**增大**
    #:   （`isolatedWallet` 是按开仓价锁定的分配额，`totalPositionInitialMargin` 按**标记价**，
    #:   两者之间的差 = `|amt| × (mark − entry) / lev`，一个 10% 的价格漂移就能把这差推到 20 以上）。
    #:
    #: `isolatedWallet` 是**交易所侧的资金分配状态**（跨仓↔逐仓划转 + 该仓位的资金费/已实现累积），
    #: 台账里没有；**也不许**把交易所读数抄进本地那一侧 —— 那是 DEF-20261031-06 判红的"自比自"。
    #: ⇒ ⚠️ **不许**为了让它变绿去调大 `available_abs`：那只是把假红推后（价格一动又红），
    #:    不是修好。处置口径（保留红 / 降级为诊断 / 改成逐仓口径另立判据）要老板拍 ——
    #:    证据与三个选项见 `工作区\实盘对账收口_20261105\修复报告.md`。
    #:
    #: 🔴 **2026-12-27 老板拍 R1（W56）**：逐仓下 `available_balance` **不再拿本地全仓式去比**
    #:    （本地 ledger 推不出 `isolatedWallet`）；改为两件事：
    #:      (a) **交易所侧自洽断言**：`availableBalance ≈ totalCrossWalletBalance`
    #:          且 `availableBalance ≈ totalWalletBalance − Σ positions[].isolatedWallet`
    #:          （容差沿用 `equity_abs=0.20`；抓响应半截/字段错位/multiAssets 翻转）；
    #:      (b) 本地侧仍逐字段严比 `total_wallet_balance` / `total_margin_balance`（±0.20）。
    #:    `available_abs` **数值保持 20.0 不变**（不再用于本地↔交易所比对）。见 `_available_selfcheck`。
    available_abs: Decimal = Decimal("20.0")
    equity_snapshot_max_gap_ms: int = 5_000

    def to_dict(self) -> dict:
        return {k: str(v) if isinstance(v, Decimal) else v for k, v in self.__dict__.items()}


#: 用哪一档容差比哪个权益字段（`available_balance` 单独一档，见 `Tolerances.available_abs`）。
_EQUITY_TOL = {"total_wallet_balance": "equity_abs",
               "total_margin_balance": "equity_abs",
               "available_balance": "available_abs"}
#: R1（2026-12-27 老板拍板）：本地 ↔ 交易所**仍逐字段严比**的两个权益字段。
#: `available_balance` 退出本地↔交易所比对（逐仓下本地推不出来），改走
#: `_available_selfcheck` 的交易所侧自洽断言。
_LOCAL_EQUITY_COMPARE: tuple[str, ...] = ("total_wallet_balance", "total_margin_balance")


@dataclass
class Anomaly:
    kind: str
    key: str
    note: str = ""
    symbol: str | None = None
    local: Any = None
    exchange: Any = None
    delta: str | None = None

    def to_dict(self) -> dict:
        return {"kind": self.kind, "key": self.key, "symbol": self.symbol,
                "note": self.note, "local": self.local, "exchange": self.exchange,
                "delta": self.delta}


@dataclass
class ReconcileReport:
    anomalies: list[Anomaly] = field(default_factory=list)
    checked: dict[str, int] = field(default_factory=dict)
    tolerances: dict = field(default_factory=dict)
    env: str = ""
    checked_at: str = ""
    #: 本地权益的**来源**（`ledger` = 本地流水推导 / `exchange_copy` = 交易所读数副本）。
    #: 只有 `ledger` 才算"权益维度真的核对过"。见模块头 §2b.1。
    equity_basis: str = ""

    #: 缺口账本分拣结果（`live_core.health.sort_accepted_gaps()` 的返回值）；`None` = **未分拣**。
    #: 只有 `apply_accepted_gaps()` 会写它 —— 本类不复制"哪些缺口算已登记/过期"的判据。
    gaps: dict | None = None
    #: 异常是否**全部**为"已登记且未过复核日"的既有缺口（`gaps_all_accepted()` 的结果）。
    accepted_ok: bool = False

    # -- 判据 -------------------------------------------------------------------
    @property
    def zero_anomaly(self) -> bool:
        """**零异常** —— 2026-12-02 起**吃缺口账本**（DEF-20261103-22 方案 B）。

        口径 = 「明细里没有异常」**或**「异常全部是已登记且未过复核日的既有缺口」。

        🔴 `gaps is None`（没调 `apply_accepted_gaps`）⇒ 有异常就是红，**fail-closed**：
        判据没被用上时不许变绿。调用方（`tick` / `intraday` / CLI）负责注入分拣结果；
        判据缺失（`live_core` 导不进来）同样保持 `accepted_ok=False`。

        ⚠️ 它**不再等价于「明细为空」** —— 消费者要判"有没有异常"请看 `anomaly_count`
        或 `live_core.health.has_anomalies(rec)`；问这个聚合字段会让整段"按 key 比账本"
        的比对被跳过（那正是 C3 / P4 / H5 本轮一起改掉的东西）。
        """
        if not self.anomalies:
            return True
        return bool(self.gaps) and self.accepted_ok

    @property
    def vacuous(self) -> bool:
        """**判据空转**：orders 与 trades 一条都没比到（DEF-20261031-06 ④）。

        单次为 `True` 不一定是错（刚开户、当天没交易），所以这里只**暴露事实**；
        「连续 N 次空转 ⇒ 判红」由 `selfcheck` 的 C10 用台账历史判 —— 那才是判据。
        """
        return int(self.checked.get("orders") or 0) == 0 and \
            int(self.checked.get("trades") or 0) == 0

    @property
    def verdict(self) -> str:
        return "ZERO_ANOMALY" if self.zero_anomaly else "ANOMALIES_FOUND"

    def by_kind(self) -> dict[str, int]:
        out = {k: 0 for k in KINDS}
        for a in self.anomalies:
            out[a.kind] = out.get(a.kind, 0) + 1
        return out

    def summary(self) -> str:
        c = self.checked
        counts = ", ".join(f"{k}={v}" for k, v in c.items())
        basis = f"；权益来源 {self.equity_basis}" if self.equity_basis else ""
        if self.zero_anomaly:
            n_acc = len((self.gaps or {}).get("accepted") or [])
            head = ("zero-anomaly：六类差异全部未命中" if not n_acc else
                    f"zero-anomaly：{len(self.anomalies)} 条异常全部为已登记缺口（未过复核日，"
                    f"reconcile.json 的明细与 n 照旧保留）")
            return (f"{head}（核对 {counts}）{basis}；容差 {self.tolerances}")
        breakdown = ", ".join(f"{k}×{n}" for k, n in self.by_kind().items() if n)
        return (f"发现 {len(self.anomalies)} 条差异（{breakdown}）；核对 {counts}{basis}"
                f"；容差 {self.tolerances}")

    def to_dict(self) -> dict:
        # 🔴 2026-12-02（DEF-20261103-22 方案 B）：`zero_anomaly` 现在可以吃缺口账本 ⇒
        #    必须同时暴露"其中几条是被豁免的"，否则 `zero_anomaly=true` + `anomaly_count=3`
        #    在 report / 台账 detail 里读起来像自相矛盾。`gaps` 只在分拣过时出现（None = 未分拣）。
        n_acc = len((self.gaps or {}).get("accepted") or [])
        gaps_view = None
        if self.gaps:
            gaps_view = {"accepted": list(self.gaps.get("accepted") or []),
                         "unregistered": list(self.gaps.get("unregistered") or []),
                         "expired": list(self.gaps.get("expired") or []),
                         "open": list(self.gaps.get("open") or []),
                         "error": self.gaps.get("error")}
        return {"verdict": self.verdict, "zero_anomaly": self.zero_anomaly,
                "anomaly_count": len(self.anomalies), "by_kind": self.by_kind(),
                "accepted_count": n_acc, "gaps": gaps_view,
                "checked": dict(self.checked), "tolerances": self.tolerances,
                "env": self.env, "checked_at": self.checked_at,
                "equity_basis": self.equity_basis, "vacuous": self.vacuous,
                "anomalies": [a.to_dict() for a in self.anomalies],
                "summary": self.summary()}

    # -- 缺口账本（2026-12-02，DEF-20261103-22 方案 B）--------------------------------
    def apply_accepted_gaps(self, st, *, today=None) -> dict:
        """按 `<st>/accepted_gaps.json` 分拣异常，决定 `zero_anomaly` 要不要吃它们。

        `st` = 状态目录（`reconcile.json` 的同级；账本文件名固定 `accepted_gaps.json`）。
        分拣语义**全部**在 `live_core.health.sort_accepted_gaps()`（与 C3 / P4 / H5 同一份实现），
        本方法只负责接线；结果同时写进 `self.gaps` / `self.accepted_ok` 并返回。

        口径（与 C3 自 2026-11-01 起、P4/H5 自 2026-11-04 起的既有口径逐条一致）：
        已登记 + 状态不是 open + 复核日未过期 ⇒ 豁免；**已过复核日 / 状态 open / 未登记 key /
        账本读不到或坏 JSON ⇒ 照红**（fail-closed，绝不当"全接受"）。

        🔴 **判据缺失不变绿**：`live_core` 导不进来时 `self.gaps={"error": ...}`、
        `accepted_ok=False` ⇒ `zero_anomaly` 仍为 False（与改之前的行为一致）。
        """
        if not self.anomalies:
            self.accepted_ok = True
            return {}
        judges = None
        for attempt in (0, 1):
            try:
                from live_core.health import gaps_all_accepted, sort_accepted_gaps
                judges = (gaps_all_accepted, sort_accepted_gaps)
                break
            except Exception:                                # noqa: BLE001
                if attempt:
                    break
                apps = Path(__file__).resolve().parents[1]
                if str(apps) not in sys.path:
                    sys.path.insert(0, str(apps))
        if judges is None:
            self.gaps = {"accepted": [], "unregistered": [], "expired": [], "open": [],
                         "error": "判据缺失：live_core.health 导入失败"}
            self.accepted_ok = False
            return self.gaps
        gaps_all_accepted, sort_accepted_gaps = judges
        self.gaps = sort_accepted_gaps([a.to_dict() for a in self.anomalies],
                                       Path(st), today=today)
        self.accepted_ok = bool(gaps_all_accepted(self.gaps))
        return self.gaps


# ---------------------------------------------------------------- 比对核心

def _cmp_dec(a: Decimal | None, b: Decimal | None, tol: Decimal) -> tuple[bool, str | None]:
    """比较两个 Decimal；返回值 `(相等, delta 描述)`。缺一侧 ⇒ 不相等（由调用方记 note）。"""
    if a is None or b is None:
        return (False, None)
    d = a - b
    if abs(d) <= tol:
        return (True, None)
    return (False, str(d))


def _match_orders(local: Sequence[dict], exch: Sequence[dict]) -> tuple[list, list, list]:
    """按 `client_order_id`（优先）或 `exchange_order_id` 配对；返回 (配对, 仅本地, 仅交易所)。"""
    def key_of(o: Mapping[str, Any]) -> list[str]:
        ks: list[str] = []
        if o.get("client_order_id"):
            ks.append(f"cid:{o['client_order_id']}")
        if o.get("exchange_order_id") is not None:
            ks.append(f"oid:{o['exchange_order_id']}")
        return ks

    used: set[int] = set()
    pairs: list[tuple[dict, dict]] = []
    for lo in local:
        lk = key_of(lo)
        hit = None
        for i, eo in enumerate(exch):
            if i in used:
                continue
            if set(lk) & set(key_of(eo)):
                hit = i
                break
        if hit is None:
            continue
        used.add(hit)
        pairs.append((lo, exch[hit]))
    only_local = [o for o in local if not any(o is p[0] for p in pairs)]
    only_exch = [o for i, o in enumerate(exch) if i not in used]
    return pairs, only_local, only_exch


def _match_trades(local: Sequence[dict], exch: Sequence[dict]) -> tuple[list, list, list, str]:
    """成交配对：优先 `(orderId, trade_id)`；退化到 `(symbol, side, qty, price)` 计数配对。"""
    strat = "order_id+trade_id"
    pairs: list[tuple[dict, dict]] = []
    used: set[int] = set()
    rest_local: list[dict] = []
    for lt in local:
        if lt.get("exchange_order_id") is None or lt.get("trade_id") is None:
            rest_local.append(lt)
            continue
        hit = None
        for i, et in enumerate(exch):
            if i in used:
                continue
            if (et.get("exchange_order_id") == lt.get("exchange_order_id")
                    and str(et.get("trade_id")) == str(lt.get("trade_id"))):
                hit = i
                break
        if hit is None:
            rest_local.append(lt)
        else:
            used.add(hit)
            pairs.append((lt, exch[hit]))
    # 退化层：同 (symbol, side, qty, price) 一对一消耗
    still_local: list[dict] = []
    for lt in rest_local:
        hit = None
        for i, et in enumerate(exch):
            if i in used:
                continue
            if (et.get("symbol") == lt.get("symbol") and et.get("side") == lt.get("side")
                    and et.get("qty") == lt.get("qty") and et.get("price") == lt.get("price")):
                hit = i
                break
        if hit is None:
            still_local.append(lt)
        else:
            used.add(hit)
            pairs.append((lt, exch[hit]))
            strat = "order_id+trade_id+composite"
    only_exch = [t for i, t in enumerate(exch) if i not in used]
    return pairs, still_local, only_exch, strat


def _equity_basis(local: Mapping[str, Any], explicit: str | None) -> str:
    """判定本地权益的**来源**（模块头 §2b.1）。`exchange_copy` = 自比自 ⇒ 必须判红。

    判定顺序（后面的不覆盖前面的）：
    ① 显式参数 > `local["equity_basis"]` 字段 > 自动推断；
    ② 自动推断：本地权益字典里出现**交易所账户原始字段名** ⇒ `exchange_copy`；
    ③ 两侧是**同一个对象**（`is`）或缺本地权益 ⇒ `exchange_copy`（物理上不可能独立）；
    ④ 其余 ⇒ `ledger`（本地推导；具体推导见 `account.local_equity_snapshot`）。
    """
    if explicit:
        return str(explicit)
    eq = local.get("equity")
    if isinstance(eq, Mapping) and eq.get("equity_basis"):
        return str(eq["equity_basis"])
    if not isinstance(eq, Mapping):
        return EQUITY_BASIS_EXCHANGE_COPY
    if any(k in eq for k in EXCHANGE_EQUITY_KEYS):
        return EQUITY_BASIS_EXCHANGE_COPY
    return EQUITY_BASIS_LEDGER


def _available_selfcheck(exchange: Mapping[str, Any], raw_acc: Mapping[str, Any],
                         ee: Mapping[str, Any], le: Mapping[str, Any], *,
                         tol: Decimal, require_equity: bool,
                         rep: "ReconcileReport") -> None:
    """R1（2026-12-27 老板拍板）：`available_balance` 的**交易所侧自洽断言**。

    读哪些字段（都来自同一次 `/fapi/v2/account` 响应）：
      * `availableBalance`（交易所可用余额；逐仓下 = 跨仓钱包余额）
      * `totalCrossWalletBalance`（跨仓钱包余额）
      * `totalWalletBalance`（钱包余额，含逐仓钱包）
      * `positions[].isolatedWallet`（每只**非零持仓**的逐仓钱包；Σ 即被逐仓锁走的部分）

    比什么（容差 = `Tolerances.equity_abs` = 0.20；**不动 `available_abs=20.0`**）：
      ① `availableBalance ≈ totalCrossWalletBalance`
      ② `availableBalance ≈ totalWalletBalance − Σ isolatedWallet`

    抓什么故障：响应半截/字段错位（`availableBalance` 缺失或对不上 cross）、`multiAssetsMargin`
    翻转（可用余额不再等于跨仓钱包）、逐仓持仓的 `isolatedWallet` 缺失/错位。
    任何一侧缺字段/类型异常 ⇒ fail-closed 判红（`EQUITY_MISMATCH key=available_balance`）。
    正常时**不再**拿本地全仓式 `equity − margin_used` 与 `availableBalance` 比（那条在逐仓下
    本地永远推不出来，见 `Tolerances.available_abs` 的 2026-11-05 实测）。
    """
    if not require_equity:
        return
    if all(ee.get(s) is None for s, _ in EQUITY_FIELDS):
        return                                      # 整体缺失已由调用方判红（key='*'），不重复报
    acc = raw_acc.get("account") if isinstance(raw_acc.get("account"), Mapping) else raw_acc
    if not isinstance(acc, Mapping):
        acc = {}
    avail = ee.get("available_balance")
    cross = _dec(_pick(acc, ("totalCrossWalletBalance",)))
    wallet = _dec(_pick(acc, ("totalWalletBalance",)))
    pos = acc.get("positions")
    if pos is None:
        pos = exchange.get("positions")
    missing = [name for name, val in (("availableBalance", avail),
                                      ("totalCrossWalletBalance", cross),
                                      ("totalWalletBalance", wallet)) if val is None]
    iso_err = None
    iso = Decimal("0")
    if pos is None:
        missing.append("positions(Σ isolatedWallet)")
    elif not isinstance(pos, (list, tuple)):
        iso_err = f"positions 类型异常：{type(pos).__name__}"
    else:
        for p in pos:
            if not isinstance(p, Mapping):
                continue
            try:
                amt = _dec(p.get("positionAmt"))
            except Exception:                       # noqa: BLE001
                amt = None
            if amt is None or amt == 0:
                continue
            iw = _dec(p.get("isolatedWallet"))
            if iw is None:
                iso_err = f"持仓 {p.get('symbol')} 缺 isolatedWallet"
                break
            iso += iw
    if missing or iso_err:
        dtl = ("；".join(x for x in (
            ("缺字段 " + ",".join(missing)) if missing else "",
            iso_err or "") if x))
        rep.anomalies.append(Anomaly(
            kind=KIND_EQUITY_MISMATCH, key="available_balance",
            local=str(avail), exchange=str(cross), delta=None,
            note=f"交易所 available 自洽断言无法执行（fail-closed）：{dtl}"))
        return
    d1 = avail - cross
    d2 = avail - (wallet - iso)
    rep.checked["equity_selfcheck.availableBalance"] = str(avail)
    rep.checked["equity_selfcheck.totalCrossWalletBalance"] = str(cross)
    rep.checked["equity_selfcheck.totalWalletBalance"] = str(wallet)
    rep.checked["equity_selfcheck.isolated_wallet_sum"] = str(iso)
    rep.checked["equity_selfcheck.delta_avail_vs_cross"] = str(d1)
    rep.checked["equity_selfcheck.delta_avail_vs_wallet_minus_iso"] = str(d2)
    bad: list[str] = []
    if abs(d1) > tol:
        bad.append(f"availableBalance − totalCrossWalletBalance = {d1}")
    if abs(d2) > tol:
        bad.append(f"availableBalance − (totalWalletBalance − Σ isolatedWallet) = {d2}")
    if bad:
        rep.anomalies.append(Anomaly(
            kind=KIND_EQUITY_MISMATCH, key="available_balance",
            local=str(avail), exchange=str(cross),
            delta=str(d1) if abs(d1) > tol else str(d2),
            note=f"交易所 available 自洽断言失败（R1，容差 {tol}）：" + "；".join(bad)))
    if le.get("available_balance") is not None and avail is not None:
        # 仅诊断留痕（不再判红）：本地全仓式 available 与交易所逐仓 available 的差
        rep.checked["equity_delta.available_balance"] = str(le["available_balance"] - avail)


def reconcile(local: Mapping[str, Any], exchange: Mapping[str, Any], *,
              tolerances: Tolerances | None = None, env: str = "",
              require_equity: bool = True,
              require_positions: bool = True,
              local_equity_basis: str | None = None,
              require_order_trade_cover: bool = True) -> ReconcileReport:
    """逐笔对账。**纯函数**（不联网、不写库）⇒ 可在自测里构造任意差异。

    `local` 支持键：`orders` / `trades` / `positions` / `equity` / `as_of_ms`（均可缺）
    `exchange` 支持键：`orders` / `trades` / `positions` / `account`（`account` 可直接是
    `/fapi/v2/account` 的原始响应）

    🔴 `local_equity_basis`（DEF-20261031-06）：本地权益的**来源**。缺省自动判定
    （交易所字段名出现在本地权益里 ⇒ `exchange_copy` ⇒ 判红），见 `_equity_basis()`。
    """
    tol = tolerances or Tolerances()
    rep = ReconcileReport(tolerances=tol.to_dict(), env=env,
                          checked_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))

    # 先归一成交 + 先配对（订单维度要用它做「成交反查下单意向」并去重）
    l_trades = [norm_trade(t) for t in (local.get("trades") or [])]
    e_trades = [norm_trade(t) for t in (exchange.get("trades") or [])]
    tpairs, t_only_local, t_only_exch, strat = _match_trades(l_trades, e_trades)

    # ---------------- ① 订单 · a) 挂单集合（仅未结束，见模块头 §3.1）
    l_orders = [norm_order(o) for o in (local.get("orders") or [])]
    l_orders_open = [o for o in l_orders if (o.get("status") or "") in OPEN_STATUSES]
    e_orders = [norm_order(o) for o in (exchange.get("orders") or [])]
    e_orders_open = [o for o in e_orders if (o.get("status") or "") in OPEN_STATUSES
                     or not o.get("status")]
    pairs, only_local, only_exch = _match_orders(l_orders_open, e_orders_open)
    rep.checked["orders_open"] = len(l_orders_open) + len(e_orders_open)
    for o in only_local:
        rep.anomalies.append(Anomaly(
            kind=KIND_MISSING_ORDER, key=_okey(o), symbol=o.get("symbol"),
            local=_slim(o), exchange=None,
            note="本地记为未结束，但交易所当前挂单里没有（可能已被拒/已结束未回填）"))
    for o in only_exch:
        rep.anomalies.append(Anomaly(
            kind=KIND_EXTRA_ORDER, key=_okey(o), symbol=o.get("symbol"),
            local=None, exchange=_slim(o),
            note="交易所有挂单，本地台账没有（手工下单？重试造出第二单？）"))
    for lo, eo in pairs:
        eq, dq = _cmp_dec(lo.get("qty"), eo.get("qty"), tol.qty_abs)
        if not eq:
            rep.anomalies.append(Anomaly(
                kind=KIND_QTY_MISMATCH, key=_okey(lo), symbol=lo.get("symbol"),
                local=str(lo.get("qty")), exchange=str(eo.get("qty")), delta=dq,
                note="订单数量不一致" if dq else "一侧缺 qty 字段，无法比对"))
        ep, dp = _cmp_dec(lo.get("price"), eo.get("price"), tol.price_abs)
        if not ep:
            rep.anomalies.append(Anomaly(
                kind=KIND_PRICE_MISMATCH, key=_okey(lo), symbol=lo.get("symbol"),
                local=str(lo.get("price")), exchange=str(eo.get("price")), delta=dp,
                note="订单价格不一致" if dp else "一侧缺 price 字段，无法比对"))

    # ---------------- ① 订单 · b) 成交反查下单意向（DEF-20261031-06 §2b.2）
    # 本系统全是 MARKET 单 ⇒ 永不挂单 ⇒ 上一步的挂单集合恒空、`checked["orders"]` 恒 0，
    # 订单维度等于没比。这里改用「交易所每笔成交的 orderId 必须在本地 orders 里有对应行」，
    # 不需要 `allOrders` 的 7 天保留窗口（`userTrades` 自带 orderId）。
    l_filled = [o for o in l_orders
                if (o.get("status") or "") in FILLED_STATUSES
                or (o.get("filled_qty") or Decimal(0)) > 0]
    l_order_oids = {str(o.get("exchange_order_id")) for o in l_orders
                    if o.get("exchange_order_id") is not None}
    l_order_cids = {str(o.get("client_order_id")) for o in l_orders if o.get("client_order_id")}
    rep.checked["orders_filled"] = len(l_filled) + len(e_trades)
    # 已被 ② 判成"交易所独有成交"的不再重复报（同一条事实只报一次）
    seen_trade_oids = {str(t.get("exchange_order_id")) for t in t_only_exch
                       if t.get("exchange_order_id") is not None}
    unseen_orphans = 0
    if require_order_trade_cover:
        for t in e_trades:
            oid = t.get("exchange_order_id")
            if oid is None or str(oid) in l_order_oids:
                continue
            cid = t.get("client_order_id")
            if cid is not None and str(cid) in l_order_cids:
                continue
            if str(oid) in seen_trade_oids:
                continue                                   # ② 已报，别重复
            # 🔴 **这条判据是有意为之，别改宽**（2026-11-04 复核，DEF-20261103-22 §4）：
            #    "交易所有成交、本地 `orders` 里没有下单意向" 包括**引擎外下单**
            #    （手工点单 / 别的工具）—— 那正是"有人绕过引擎动了这个账户"，
            #    是老板最该知道的信号。曾试过"无 `clientOrderId` 就豁免"，
            #    但 `test_recon_truth.py` 的 B2/B5 明确要求这类**必须判红** ⇒ 已撤回。
            #    真属已核实的手工操作 ⇒ 走 `_state\缺口账本\实盘对账.json` 登记 accepted
            #    （老板签字，带复核日），不是把判据改宽。
            unseen_orphans += 1
            rep.anomalies.append(Anomaly(
                kind=KIND_EXTRA_ORDER, key=f"trade-without-order:oid:{oid}",
                symbol=t.get("symbol"), local=None, exchange=_slim(t),
                note="交易所有这笔成交，本地 `orders` 里却查不到下单意向（MARKET 单不进 "
                     "openOrders ⇒ 旧口径下这类差异恒被漏掉）：手工下单 / 绕过台账的路径 / 台账丢行"))
        rep.checked["orders_orphan_trades"] = unseen_orphans
    rep.checked["orders"] = rep.checked["orders_open"] + rep.checked["orders_filled"]

    # ---------------- ② 成交（逐笔）
    rep.checked["trades"] = len(l_trades) + len(e_trades)
    rep.checked["trade_pairs"] = len(tpairs)
    if strat != "order_id+trade_id":
        rep.checked["trades_paired_by_composite"] = 1
    for t in t_only_local:
        rep.anomalies.append(Anomaly(
            kind=KIND_MISSING_ORDER, key=_tkey(t), symbol=t.get("symbol"),
            local=_slim(t), exchange=None,
            note=f"本地有这笔成交，交易所成交列表里没有（配对策略 {strat}）"))
    for t in t_only_exch:
        rep.anomalies.append(Anomaly(
            kind=KIND_EXTRA_ORDER, key=_tkey(t), symbol=t.get("symbol"),
            local=None, exchange=_slim(t),
            note=f"交易所有这笔成交，本地没有（配对策略 {strat}）"))
    for lt, et in tpairs:
        eq, dq = _cmp_dec(lt.get("qty"), et.get("qty"), tol.qty_abs)
        if not eq:
            rep.anomalies.append(Anomaly(
                kind=KIND_QTY_MISMATCH, key=_tkey(lt), symbol=lt.get("symbol"),
                local=str(lt.get("qty")), exchange=str(et.get("qty")), delta=dq,
                note="成交数量不一致" if dq else "一侧缺 qty，无法比对"))
        ep, dp = _cmp_dec(lt.get("price"), et.get("price"), tol.price_abs)
        if not ep:
            rep.anomalies.append(Anomaly(
                kind=KIND_PRICE_MISMATCH, key=_tkey(lt), symbol=lt.get("symbol"),
                local=str(lt.get("price")), exchange=str(et.get("price")), delta=dp,
                note="成交价格不一致" if dp else "一侧缺 price，无法比对"))

    # ---------------- ③ 持仓
    l_pos = [norm_position(p) for p in (local.get("positions") or [])]
    e_pos = [norm_position(p) for p in (exchange.get("positions") or [])]
    if require_positions and not e_pos:
        rep.anomalies.append(Anomaly(
            kind=KIND_POSITION_MISMATCH, key="*", note="交易所持仓为空 ⇒ 无法比对（fail-closed）"))
    lmap = {(p.get("symbol"), p.get("position_side") or "BOTH"): p for p in l_pos}
    emap = {(p.get("symbol"), p.get("position_side") or "BOTH"): p for p in e_pos}
    rep.checked["positions"] = len(set(lmap) | set(emap))
    for k in sorted(set(lmap) | set(emap), key=str):
        lp, ep_ = lmap.get(k), emap.get(k)
        lq = (lp or {}).get("qty") or Decimal("0")
        eq_ = (ep_ or {}).get("qty") or Decimal("0")
        same, d = _cmp_dec(lq, eq_, tol.position_qty_abs)
        if not same:
            rep.anomalies.append(Anomaly(
                kind=KIND_POSITION_MISMATCH, key=f"{k[0]}/{k[1]}", symbol=k[0],
                local=str(lq), exchange=str(eq_), delta=d,
                note="净持仓不一致" if d else "一侧缺持仓数量，无法比对"))
            continue
        if lq != 0:
            epx, dp2 = _cmp_dec((lp or {}).get("entry_price"), (ep_ or {}).get("entry_price"),
                                tol.position_price_abs)
            if not epx:
                rep.anomalies.append(Anomaly(
                    kind=KIND_POSITION_MISMATCH, key=f"{k[0]}/{k[1]}/entryPrice",
                    symbol=k[0], local=str((lp or {}).get("entry_price")),
                    exchange=str((ep_ or {}).get("entry_price")), delta=dp2,
                    note="持仓数量一致但开仓均价不一致" if dp2 else "开仓均价缺一侧"))

    # ---------------- ④ 权益
    le = norm_equity(local.get("equity") or {})
    raw_acc = exchange.get("account") or {}
    ee = norm_equity(raw_acc.get("account") if isinstance(raw_acc.get("account"), dict)
                     else raw_acc)
    if require_equity and all(ee[snake] is None for snake, _ in EQUITY_FIELDS):
        rep.anomalies.append(Anomaly(
            kind=KIND_EQUITY_MISMATCH, key="*", note="交易所账户权益缺失 ⇒ 无法比对（fail-closed）"))
    rep.checked["equity_fields"] = sum(1 for snake, _ in EQUITY_FIELDS
                                          if ee[snake] is not None)
    # 🔴 来源判定优先于数值比对（DEF-20261031-06 §2b.1）：本地权益若是交易所读数的副本，
    #    下面的逐字段比对**结构上恒等**，比出"零差异"是假绿 ⇒ 先判来源，再判数值。
    rep.equity_basis = _equity_basis(local, local_equity_basis)
    if require_equity and rep.equity_basis == EQUITY_BASIS_EXCHANGE_COPY:
        rep.anomalies.append(Anomaly(
            kind=KIND_EQUITY_MISMATCH, key="*", local="exchange_copy", exchange="account",
            note="本地权益是**交易所账户读数的副本**（两侧同一份 account 字典）⇒ 权益维度"
                 "是自己跟自己比，等于没核对（fail-closed 判红）。修法："
                 "`account.local_equity_snapshot()` 用本地流水推导本地权益再传进来"))
    # 快照时差提示（超过阈值只提示，不判红：未实现盈亏本来就会动）
    l_as, e_as = le.get("as_of_ms"), ee.get("as_of_ms")
    try:
        if l_as is not None and e_as is not None:
            gap = abs(int(l_as) - int(e_as))
            if gap > tol.equity_snapshot_max_gap_ms:
                rep.checked["equity_snapshot_gap_ms"] = gap
    except (TypeError, ValueError):
        pass
    # R1（2026-12-27 老板拍板）：本地↔交易所只严比 wallet / margin（±equity_abs=0.20）；
    # `available_balance` 改走交易所侧自洽断言（`_available_selfcheck`）。
    for snake in _LOCAL_EQUITY_COMPARE:
        _tol = getattr(tol, _EQUITY_TOL.get(snake, "equity_abs"))
        eqf, df = _cmp_dec(le[snake], ee[snake], _tol)
        if not eqf:
            rep.anomalies.append(Anomaly(
                kind=KIND_EQUITY_MISMATCH, key=snake, local=str(le[snake]),
                exchange=str(ee[snake]), delta=df,
                note=("权益不一致" if df else "一侧缺该权益字段，无法比对")
                     + (f"（本字段容差 {_tol}）" if snake in _EQUITY_TOL else "")))
        if le[snake] is not None and ee[snake] is not None:
            # 不论是否超限都把差值记进 checked（可见、便于事后标定噪声；`_cmp_dec` 相等时不给 delta）
            rep.checked[f"equity_delta.{snake}"] = str(le[snake] - ee[snake])
    _available_selfcheck(exchange, raw_acc, ee, le, tol=tol.equity_abs,
                         require_equity=require_equity, rep=rep)

    return rep


def _okey(o: Mapping[str, Any]) -> str:
    if o.get("client_order_id"):
        return f"cid:{o['client_order_id']}"
    if o.get("exchange_order_id") is not None:
        return f"oid:{o['exchange_order_id']}"
    return f"nolink:{o.get('symbol')}/{o.get('side')}/{o.get('qty')}@{o.get('price')}"


def _tkey(t: Mapping[str, Any]) -> str:
    if t.get("exchange_order_id") is not None and t.get("trade_id") is not None:
        return f"oid:{t['exchange_order_id']}/tid:{t['trade_id']}"
    if t.get("client_order_id"):
        return f"cid:{t['client_order_id']}"
    return f"composite:{t.get('symbol')}/{t.get('side')}/{t.get('qty')}@{t.get('price')}"


def _slim(d: Mapping[str, Any]) -> dict:
    """报告里只放可读摘要（不要把 raw 全塞进去，报告要能贴进缺陷单）。"""
    return {k: (str(v) if isinstance(v, Decimal) else v)
            for k, v in d.items() if k != "raw" and v is not None}


# ---------------------------------------------------------------- 取真值（可选，需凭据）

def fetch_exchange_truth(client: Any, *, symbols: Sequence[str] | None = None,
                         trades_days: int = 1) -> dict:
    """用 `binance_um.UmClient` 拉一次交易所真值（orders/trades/positions/account）。

    ⚠️ 只读端点。`trades` 按 symbol 逐个拉（`userTrades` 必须带 symbol）；
    `trades_days` 默认 1 天（对账建议每日一次、窗口 = 上一个结算周期）。
    """
    import time as _time

    orders = client.open_orders() if not symbols else client.open_orders()
    positions = client.position_risk()
    account = client.account()
    # W56（2026-12-27）：同 `tick.sync_fills` —— userTrades 的 endTime 必须用交易所对齐时钟，
    # 否则 testnet 时钟快 57s 时刚成交的 fill 会被排除在查询窗口外，当轮对账假红。
    _fn = getattr(client, "now_ms", None)
    try:
        end = int(_fn()) if callable(_fn) else int(_time.time() * 1000)
    except Exception:                                          # noqa: BLE001
        end = int(_time.time() * 1000)
    start = end - int(trades_days) * 86_400_000
    trades: list = []
    syms = list(symbols or sorted({o.get("symbol") for o in orders if o.get("symbol")}
                                  | {p.get("symbol") for p in positions
                                     if p.get("symbol") and _dec(p.get("positionAmt"))}))
    for s in syms:
        trades.extend(client.user_trades(s, start_ms=start, end_ms=end))
    return {"orders": orders, "trades": trades, "positions": positions, "account": account}


# ---------------------------------------------------------------- CLI

def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="reconcile.py",
        description="本地台账 vs 交易所真值逐笔对账（纯比对；零异常显式输出 zero-anomaly）")
    p.add_argument("--local", required=True, help="本地台账 JSON 文件（orders/trades/positions/equity）")
    p.add_argument("--exchange", help="交易所真值 JSON 快照文件（orders/trades/positions/account）")
    p.add_argument("--env", default="", help="环境标签（仅写进报告）")
    p.add_argument("--state", default=None,
                   help="状态目录：给了才按 `<state>/accepted_gaps.json` 判『已登记且未过期的"
                        "异常不算异常』（2026-12-02，DEF-20261103-22 方案 B）；不给 = 旧行为")
    p.add_argument("--equity-abs", default="0.01", help="权益容差（默认 0.01 USDT）")
    p.add_argument("--qty-abs", default="0", help="数量容差（默认 0，严格相等）")
    p.add_argument("--price-abs", default="0", help="价格容差（默认 0，严格相等）")
    p.add_argument("--json", action="store_true", help="输出 JSON envelope")
    a = p.parse_args(argv)
    try:
        local = json.loads(Path(a.local).read_text(encoding="utf-8"))
        exchange = {}
        if a.exchange:
            exchange = json.loads(Path(a.exchange).read_text(encoding="utf-8"))
        tol = Tolerances(qty_abs=Decimal(a.qty_abs), price_abs=Decimal(a.price_abs),
                         equity_abs=Decimal(a.equity_abs))
        rep = reconcile(local, exchange, tolerances=tol, env=a.env)
    except FileNotFoundError as e:
        print(f"文件不存在：{e}", file=sys.stderr)
        return 2
    except (json.JSONDecodeError, InvalidOperation) as e:
        print(f"输入解析失败：{e}", file=sys.stderr)
        return 2
    # 🔴 2026-12-02（DEF-20261103-22 方案 B）：`--state` 给了才吃缺口账本。
    #    不给 ⇒ 逐位保持旧行为（有异常就是 rc=1），免得脚本化调用在没准备 state 时变绿。
    if a.state and rep.anomalies:
        rep.apply_accepted_gaps(a.state)
    if a.json:
        print(json.dumps(rep.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(f"[{rep.verdict}] {rep.summary()}")
        if rep.gaps and rep.gaps.get("accepted"):
            print(f"  已登记缺口 {len(rep.gaps['accepted'])} 条（未过复核日 ⇒ 不计入 zero_anomaly）："
                  f"{', '.join(map(str, rep.gaps['accepted'][:6]))}"
                  + ("…" if len(rep.gaps["accepted"]) > 6 else ""))
        if rep.gaps and rep.gaps.get("error"):
            print(f"  ⚠ 缺口账本不可用：{rep.gaps['error']}（按未登记处理 ⇒ 照红）")
        if rep.vacuous:
            print("  ⚠ 判据空转：orders/trades 一条都没比到（本次结论不构成『账对得上』）")
        for an in rep.anomalies:
            print(f"  - {an.kind} key={an.key} symbol={an.symbol} "
                  f"local={an.local} exchange={an.exchange} delta={an.delta} | {an.note}")
    return 0 if rep.zero_anomaly else 1


if __name__ == "__main__":
    raise SystemExit(main())
