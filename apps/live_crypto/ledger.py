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
| `funding` | **资金费流水**（DEF-20261031-15：回测计、实盘必须也计） | `(symbol, ts)` 应用层去重 |

## 写库纪律（项目硬约束 5）

* **禁用 `executemany`**（DuckLake/sqlite 上都慢且可能静默不落库）⇒ 一律批量 `INSERT … SELECT`
  或单条 `INSERT`（本表都是小批量，单条即可，但**必须写后读回核对行数**）。
* 台账是**自己的 sqlite-backed duckdb 文件**（不是 lake），单写者 = 调度器进程。
* 🔴 **安全态零写入**（DEF-20261031-10，2026-11-01）：`ADATA_CRYPTO_EXEC != on` 或 `dry_run`
  的一轮**不许往台账写事实行** —— 台账语义是「**有行 = 有仓/有单**」，演练行混进去就不可信
  （假 PnL 污染统计、占位压制真实开仓、EXEC 打开后对假仓产生假出场并永久 -2022 重试）。
  拦截点放在**台账这一侧**（`open_event` / `record_run`），不放在调用方的 `if` 里 ——
  这样将来新增任何调用方都污染不了事实仓。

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
import sys
import time
from dataclasses import dataclass
from pathlib import Path

#: 🔴 GBK 控制台（Windows 计划任务 / 管道重定向）打 `⇒` / `⚠` 会 UnicodeEncodeError 崩在打印上
#: （`.agents/docs/已知陷阱.md` 第 14 条，2026-10-18 又踩一次）。本模块的判据叙述里带这些字符
#: ⇒ 入口必须先把 stdout/stderr 钉到 utf-8。**只影响编码，不改行为**。
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:                                      # pragma: no cover
    pass

DDL = (
    """CREATE TABLE IF NOT EXISTS orders (
        client_order_id VARCHAR, exch_order_id BIGINT, symbol VARCHAR, side VARCHAR,
        order_type VARCHAR, qty DOUBLE, price DOUBLE, reduce_only BOOLEAN,
        status VARCHAR, intent_ts VARCHAR, result_ts VARCHAR, raw VARCHAR,
        px_source VARCHAR, leg VARCHAR)""",
    #: 就地迁移（幂等；失败不阻断 —— 只为老库补列）
    """CREATE TABLE IF NOT EXISTS fills (
        trade_id BIGINT, exch_order_id BIGINT, client_order_id VARCHAR, symbol VARCHAR,
        side VARCHAR, price DOUBLE, qty DOUBLE, quote_qty DOUBLE, fee DOUBLE,
        fee_asset VARCHAR, realized_pnl DOUBLE, is_maker BOOLEAN, ts VARCHAR,
        leg VARCHAR)""",
    #: 🔴 `margin` 的口径 **2026-11-05 改了**（DEF-20261103-23）：
    #: 从「开仓价锁定量 `|amt|×entry/lev`」改成「**与交易所账户级占用同一口径的占用量**」
    #: （`positionInitialMargin` → `|notional|/lev` → `|amt|×mark/lev` 逐级回退），
    #: 证据见 `margin_of_position()` 的 docstring。旧口径**没丢**，存在 `margin_entry` 列里。
    #: `margin_basis` 记录这一行到底走的哪一档 —— 没有它，"Σ 对不上"就只能猜。
    """CREATE TABLE IF NOT EXISTS positions (
        ts VARCHAR, symbol VARCHAR, amt DOUBLE, entry_price DOUBLE, mark_price DOUBLE,
        unrealized DOUBLE, leverage DOUBLE, margin DOUBLE,
        margin_basis VARCHAR, margin_entry DOUBLE)""",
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
    # 2026-11-01（DEF-20261031-15）：资金费流水。回测里 `funding=real` 是计入的，
    # 而实盘台账此前**没有任何资金费字段/流水**（7 天持仓约 0.21% 名义额的漏计）。
    # `income_type` 保留交易所原文（`FUNDING_FEE` / `COMMISSION` / `REALIZED_PNL`…），
    # 只入账 `FUNDING_FEE`；其余类型先不写（口径没定就别混进来）。
    """CREATE TABLE IF NOT EXISTS funding (
        symbol VARCHAR, ts VARCHAR, amount DOUBLE, asset VARCHAR,
        income_type VARCHAR, tran_id BIGINT, raw VARCHAR)""",
    # 🔴 2026-11-04（老板拍板的设计变更，DEF-20261104-05 ③）：**转账/划转流水**。
    #
    # ## 为什么必须有这张表（不是 testnet 专供）
    # 本地权益推导 `wallet = 基线 + 已实现 − 手续费 + 资金费 + **转账**`，此前**没有转账项**
    # ⇒ 只要账户有过资金进出，`local_equity` 与交易所 `totalWalletBalance` 就**恒差一个转账额**
    # （实测 2026-11-04：差 −23.47，其中 21.83 是转账、1.80 是资金费）。
    #
    # * **testnet**：币安模拟账户在「资金重置」时会把余额**拉回 5,000 USDT**，
    #   交易所把这笔记为 `incomeType=TRANSFER`（实测 2026-10-27T08:06:59Z +20.87609282，
    #   正是老板查到的"重置拉回 5000"）。
    # * **主网**：真实的**充值 / 提现**同样记 `TRANSFER`。
    # ⇒ 所以这张表**不是给 testnet 打的补丁**，主网同样需要；把它当"资金进出账本"用。
    #
    # ## 口径与去重（实测踩点）
    # 交易所 `/fapi/v1/income` 的 TRANSFER 行 **`tranId` 恒为 0**、`symbol` 为空串
    # （实测 3 笔全是 `tranId=0`）⇒ **不能拿 tranId 当唯一键**（会把不同笔互相覆盖），
    # 去重退化为 `(ts, amount)`（时间戳已精确到秒、金额到 1e-8，实测 3 笔互不相同）。
    """CREATE TABLE IF NOT EXISTS transfers (
        symbol VARCHAR, ts VARCHAR, amount DOUBLE, asset VARCHAR,
        income_type VARCHAR, tran_id BIGINT, raw VARCHAR)""",
    # 2026-10-24（加密 5m 事件策略上线）：日频目标权重口径表达不了"一笔事件"，
    # 事件仓必须自带生命周期（止损/移动止盈/到期）与计划出场时刻 ⇒ 单独一张表。
    # `event_id` 由「信号 bar 开仓毫秒 + 标的 + 层」确定性派生 ⇒ 同一根 bar 重跑**幂等**。
    """CREATE TABLE IF NOT EXISTS intraday_positions (
        event_id VARCHAR, symbol VARCHAR, layer VARCHAR,
        entry_ts VARCHAR, entry_px DOUBLE, qty DOUBLE, notional DOUBLE, leverage DOUBLE,
        stop_px DOUBLE, arm_px DOUBLE, trail_px DOUBLE,
        max_high DOUBLE, entry_bar_ms BIGINT, planned_exit_ms BIGINT, hold_bars INTEGER,
        last_judged_ms BIGINT,
        exit_ts VARCHAR, exit_bar_ms BIGINT, exit_px DOUBLE, exit_reason VARCHAR,
        pnl DOUBLE, fee DOUBLE, status VARCHAR,
        entry_order_id BIGINT, exit_order_id BIGINT, meta VARCHAR)""",
)

#: 就地迁移（幂等）：老库补列用。**只加不删**，失败不阻断（列已存在/DuckDB 版本差异）。
MIGRATIONS = (
    "ALTER TABLE orders ADD COLUMN IF NOT EXISTS px_source VARCHAR",
    # DEF-20261031-15③ / -16③（2026-11-01）：**计划价**（signal_px）。
    # `orders.price` 在 `record_order_result` 里会被**成交均价**覆盖 ⇒ 事后无法反推滑点。
    # `signal_px` 单独一列保存"下单那一刻的参考价"（= 计划价；滑点 = price/signal_px − 1）。
    "ALTER TABLE orders ADD COLUMN IF NOT EXISTS signal_px DOUBLE",
    # DEF-20261103-23（2026-11-05）：`positions` 补两列 —— 老库补列走这里（幂等，只加不删）。
    #   `margin_basis` = 这一行 `margin` 走的哪一档口径（exchange / notional_over_lev /
    #                    mark_over_lev / entry_over_lev / zero）；缺它就无法事后判"Σ 对不上"
    #                    是记错了还是口径不同。
    #   `margin_entry` = **旧口径**（`|amt|×entry/lev`，开仓时锁定量）。改口径时不许把旧值
    #                    丢掉：复盘/回测对照要的是这一档。
    "ALTER TABLE positions ADD COLUMN IF NOT EXISTS margin_basis VARCHAR",
    "ALTER TABLE positions ADD COLUMN IF NOT EXISTS margin_entry DOUBLE",
    # W71 C2（2026-12-28）：**显式 leg 列**（`iso` / `r5`；旧策略/旧行 NULL）。
    # orders 记下单时的腿（供 manage 认 ISOI 减档）；fills 由 cid→orders 回填（`record_fills`）。
    "ALTER TABLE orders ADD COLUMN IF NOT EXISTS leg VARCHAR",
    "ALTER TABLE fills ADD COLUMN IF NOT EXISTS leg VARCHAR",
)


def exec_enabled() -> bool:
    """`ADATA_CRYPTO_EXEC` 的**唯一解析点**（与 intraday/tick/preflight/scheduler 同口径）。

    为什么台账要读这个变量（DEF-20261031-10）：安全态的判据必须和引擎用**同一个**真值 ——
    台账侧另发明一套开关（构造参数/环境变量/自定义标志）就是第二个真相来源，
    迟早与引擎不一致，而那时台账已经写成事实了。
    """
    return (os.environ.get("ADATA_CRYPTO_EXEC") or "").strip().lower() in (
        "1", "true", "on", "yes")


def _summary_is_dry(summary: dict | str | None) -> bool:
    """从 `runs.summary` 判断"这一轮是不是只读/演练轮"（与 `soak._summary_dry` 同口径）。

    三个引擎（`intraday` / `tick` / `magic`）都会把 `dry_run=bool(dry_run or not exec_on)`
    写进 summary ⇒ 有它就能判；**没有这个字段 = 旧格式 ⇒ 按非演练处理**（不猜）。
    """
    obj = summary
    if isinstance(summary, (str, bytes)):
        try:
            obj = json.loads(summary)
        except (ValueError, TypeError):
            return False
    if not isinstance(obj, dict):
        return False
    if "dry_run" in obj:
        return bool(obj.get("dry_run"))
    if "exec_on" in obj:
        return not bool(obj.get("exec_on"))
    return False


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _iso_from_ms(ms) -> str | None:
    """Binance 的**毫秒时间戳** → 台账统一的 `YYYY-MM-DDTHH:MM:SS`（**UTC**）；坏值 ⇒ `None`。

    为什么需要它（2026-11-04，DEF-20261104-05 ②）：`/fapi/v1/income` 的时间字段叫
    **`time`（毫秒整数）**，而 `record_funding` 原先只认 `time_iso` / `ts` ⇒ 真实流水全落到
    `_now()` 分支，**每一行都被写成"此刻"**（实测 31 行同一个 ts）。台账时间戳一律是
    UTC 的 `YYYY-MM-DDTHH:MM:SS`（见 `equity.ts` / `fills.ts`），这里保持一致。

    ⚠️ 坏值返回 `None` 而不是 `_now()` —— 让调用方自己决定"没有时间就别猜"。
    """
    try:
        v = int(ms)
    except (TypeError, ValueError):
        return None
    if v <= 0:
        return None
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(v / 1000))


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
        # 🔴 老库补列（幂等）：`orders` 原表没有 `px_source`（2026-10-28 新增成交价来源）。
        #    生产台账已经存在，不能靠"重建表"升级 —— 只能就地加列。
        for _st in MIGRATIONS:
            try:
                con.execute(_st)
            except Exception:                            # noqa: BLE001
                pass                                     # 列已存在/不支持 ⇒ 不阻断
        return con

    # -- 写入 ------------------------------------------------------------------
    def record_intent(self, client_order_id: str, symbol: str, side: str, qty: float,
                      *, price: float | None = None, order_type: str = "MARKET",
                      reduce_only: bool = False,
                      signal_px: float | None = None,
                      leg: str | None = None) -> bool:
        """记录**意向**（在下单前调用 —— 崩溃后要能回答"我发过没有"）。

        `signal_px` = **计划价**（DEF-20261031-15③ / -16③，2026-11-01）：下单那一刻算这张单
        用的参考价（信号 bar 收盘价 / 目标价）。没有它，事后无法逐笔反推滑点
        （`orders.price` 会被成交均价覆盖）。缺省 `None` ⇒ 留空，**不编数**。

        返回 `True` = 新写入；`False` = **该 cid 已存在**（2026-10-27 起返回值有意义：
        旧实现静默 `return`，而"同一 cid 再次出现"其实意味着 **键设计坏了**，
        调用方必须当失败处理 —— 见 DEF-20261027-23 与 `executor.execute`）。
        """
        con = self._con()
        try:
            exists = con.execute(
                "SELECT count(*) FROM orders WHERE client_order_id = ?",
                [client_order_id]).fetchone()[0]
            if exists:
                return False                            # 重复 cid：由调用方决定怎么处置
            con.execute(
                # ⚠️ **必须写列名**，不能用位置式 VALUES：2026-10-28 加 `px_source` 列时，
        #    位置式那条立刻报 "table orders has 13 columns but 12 values were supplied"。
        #    加列是常态，位置式 INSERT 迟早再炸一次。
        "INSERT INTO orders (client_order_id, exch_order_id, symbol, side, order_type, "
        "qty, price, reduce_only, status, intent_ts, result_ts, raw, signal_px, leg) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [client_order_id, None, symbol, side, order_type, float(qty),
                 None if price is None else float(price), bool(reduce_only),
                 "INTENT", _now(), None, None,
                 None if signal_px is None else float(signal_px),
                 (str(leg) if leg not in (None, "") else None)])
            return True
        finally:
            con.close()

    def record_order_result(self, client_order_id: str, exch_order_id: int | None,
                            status: str, raw: dict | None = None,
                            *, price: float | None = None,
                            px_source: str | None = None,
                            signal_px: float | None = None) -> None:
        """回填交易所结果。`price` = **成交均价**（2026-10-28 新增）。

        为什么必须有：没有成交价，台账就无法归因盈亏（老板要看超额数），
        对账也只能按 `(symbol,side,qty)` 模糊配对。
        取不到价格时传 `None` + `px_source="unknown"` —— **留空，不编数**。

        🔴 **计划价不被覆盖**（DEF-20261031-15③，2026-11-01）：写成交价之前，
        先把 `orders.price` 里已有的值搬进 `signal_px`（若 `signal_px` 还是空）——
        否则"成交价覆盖计划价"，滑点永远反推不出来。显式传 `signal_px` 时以显式值为准。
        """
        con = self._con()
        try:
            # `price` 为 None 时**不覆盖**已有值（有些路径先写后补）
            if price is None:
                con.execute(
                    "UPDATE orders SET exch_order_id = ?, status = ?, result_ts = ?, raw = ?, "
                    "signal_px = COALESCE(signal_px, ?) WHERE client_order_id = ?",
                    [exch_order_id, status, _now(),
                     None if raw is None else self._slim_json(raw),
                     None if signal_px is None else float(signal_px), client_order_id])
            else:
                con.execute(
                    "UPDATE orders SET exch_order_id = ?, status = ?, result_ts = ?, raw = ?, "
                    "signal_px = COALESCE(?, signal_px, price), price = ?, px_source = ? "
                    "WHERE client_order_id = ?",
                    [exch_order_id, status, _now(),
                     None if raw is None else self._slim_json(raw),
                     None if signal_px is None else float(signal_px),
                     float(price), px_source, client_order_id])
        finally:
            con.close()

    def record_algo_fill_order(self, client_order_id: str, exch_order_id: int, *,
                               symbol: str, side: str, qty: float,
                               price: float | None = None,
                               order_type: str = "STOP_MARKET",
                               reduce_only: bool = True,
                               intent_ts: str | None = None,
                               result_ts: str | None = None,
                               raw: dict | None = None,
                               px_source: str = "algo") -> bool:
        """补记**交易所侧条件单触发**所产生的真实订单（2026-11-13，DEF-20261113-06）。

        ## 背景：为什么这条路径没有 `record_intent()`

        实盘止损 = `magic.sync_signal_stops` 挂的 `closePosition=true` 条件单
        （2026-11-11 老板令：策略止损单即唯一止损）。条件单**触发时**是**交易所**生成真实订单，
        我们**没有发这张单** ⇒ 没有 `record_intent()` 可写 ⇒ `orders` 表里没有这一行
        ⇒ `fills.client_order_id` 反查不到 ⇒ 对账判 `EXTRA_ORDER`（"有人绕过引擎"）。
        这不是"对账误报"，是**台账缺了一行事实**；补的是事实，不是把判据改宽。

        ## 调用方必须自己先证明归属（本方法不替你判）

        * `client_order_id` 必须是条件单的 `clientAlgoId`，且**带我方前缀**（`mxsl-…`）；
        * `exch_order_id` 必须是条件单里**非空**的 `actualOrderId`，且等于某笔成交的 `orderId`。

        证明不了 ⇒ **不许调本方法**（留空 ⇒ 对账照旧报 `EXTRA_ORDER`）。
        对账那条判据是"有人绕过引擎动了账户"的唯一信号，不能拿它补窟窿。

        返回 `True` = 新写入；`False` = 已有同 `client_order_id`/`exch_order_id` 的行（幂等）。
        """
        if not str(client_order_id or "").strip():
            raise ValueError("record_algo_fill_order: client_order_id 不能为空")
        con = self._con()
        try:
            dup = con.execute(
                "SELECT count(*) FROM orders WHERE client_order_id = ? "
                "OR (exch_order_id IS NOT NULL AND exch_order_id = ?)",
                [client_order_id, int(exch_order_id)]).fetchone()[0]
            if dup:
                return False
            con.execute(
                "INSERT INTO orders (client_order_id, exch_order_id, symbol, side, order_type, "
                "qty, price, reduce_only, status, intent_ts, result_ts, raw, px_source) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [client_order_id, int(exch_order_id), symbol, side.upper(),
                 str(order_type or "STOP_MARKET"), float(qty),
                 None if price is None else float(price), bool(reduce_only),
                 "FILLED", str(intent_ts or _now()), str(result_ts or _now()),
                 None if raw is None else self._slim_json(raw),
                 px_source])
            return True
        finally:
            con.close()

    def record_adopted_order(self, exch_order_id: int, *, client_order_id: str | None,
                             symbol: str, side: str, qty: float,
                             price: float | None = None, order_type: str = "MARKET",
                             reduce_only: bool = False, status: str = "FILLED",
                             intent_ts: str | None = None, result_ts: str | None = None,
                             raw: dict | None = None,
                             px_source: str = "adopted") -> bool:
        """补记**交易所侧真实存在、本台账没下过**的订单（2026-12-07，换策略承接）。

        ## 与 `record_algo_fill_order` 的分工（别混）

        * `record_algo_fill_order` = **条件单触发**产生的单：cid 必须是带我方前缀的
          `clientAlgoId`（用来证明"这单是我们挂的"）；
        * 本方法 = **上一个策略容器**留下的单：cid 直接取交易所 `allOrders` 的原值
          （老容器用同一套 `build_client_order_id`），拿不到才用
          `carryover-ORD-<orderId>` 标记来源。

        ## 为什么必须补（2026-12-07 10:24 实测）

        换策略 = 新卷新台账，账户却还是同一个。新容器把平仓成交拉进 `fills` 后，
        对账按「交易所有成交、本地 `orders` 没有对应行」判 `EXTRA_ORDER`
        ⇒ 明明是清账，读数反而更差。补的是**事实**（那些单真的存在过），不是放宽判据。

        幂等：同 `exch_order_id` 已有行 ⇒ 返回 `False`，不重复写。
        """
        con = self._con()
        try:
            dup = con.execute(
                "SELECT count(*) FROM orders WHERE exch_order_id = ?",
                [int(exch_order_id)]).fetchone()[0]
            if dup:
                return False
            con.execute(
                "INSERT INTO orders (client_order_id, exch_order_id, symbol, side, order_type, "
                "qty, price, reduce_only, status, intent_ts, result_ts, raw, px_source) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [str(client_order_id or f"carryover-ORD-{int(exch_order_id)}"),
                 int(exch_order_id), str(symbol), str(side).upper(), str(order_type or "MARKET"),
                 float(qty), None if price is None else float(price), bool(reduce_only),
                 str(status or "UNKNOWN"), str(intent_ts or _now()),
                 str(result_ts or intent_ts or _now()),
                 None if raw is None else self._slim_json(raw), px_source])
            return True
        finally:
            con.close()

    def record_fills(self, fills: list[dict]) -> int:
        """成交写入（按 `trade_id` 去重）。返回**实际新增**行数（调用侧要读回核对）。

        W71 C2（2026-12-28）：`fills.leg` = 显式腿（`iso`/`r5`）。row 自带 `leg` 优先；
        否则按 `client_order_id`（其次 `exchange order_id`）从 `orders.leg` 回填；
        都没有 ⇒ NULL（旧策略/条件单/承接单，读方容错）。**显式列名插入**（加法列不炸）。
        """
        if not fills:
            return 0
        con = self._con()
        try:
            # 预取 cid / exch_order_id → leg（只取有 leg 的行；旧库/旧单为空）
            by_cid: dict[str, str] = {}
            by_oid: dict[int, str] = {}
            try:
                for cid, oid, lg in con.execute(
                        "SELECT client_order_id, exch_order_id, leg FROM orders "
                        "WHERE leg IS NOT NULL").fetchall():
                    if cid and str(cid).strip():
                        by_cid[str(cid)] = str(lg)
                    if oid is not None:
                        try:
                            by_oid[int(oid)] = str(lg)
                        except (TypeError, ValueError):
                            pass
            except Exception:                                  # noqa: BLE001 —— leg 列缺失的老库容错
                by_cid, by_oid = {}, {}
            before = con.execute("SELECT count(*) FROM fills").fetchone()[0]
            for f in fills:
                leg = f.get("leg")
                if leg in (None, ""):
                    cid = f.get("client_order_id")
                    if cid not in (None, ""):
                        leg = by_cid.get(str(cid))
                if leg in (None, "") and f.get("order_id") is not None:
                    try:
                        leg = by_oid.get(int(f.get("order_id")))
                    except (TypeError, ValueError):
                        leg = None
                leg = str(leg) if leg not in (None, "") else None
                con.execute(
                    "INSERT INTO fills (trade_id, exch_order_id, client_order_id, symbol, "
                    "side, price, qty, quote_qty, fee, fee_asset, realized_pnl, is_maker, "
                    "ts, leg) SELECT ?,?,?,?,?,?,?,?,?,?,?,?,?,? WHERE NOT EXISTS "
                    "(SELECT 1 FROM fills WHERE trade_id = ?)",
                    [int(f["trade_id"]), int(f.get("order_id") or 0), f.get("client_order_id"),
                     f["symbol"], f.get("side"), float(f.get("price") or 0),
                     float(f.get("qty") or 0), float(f.get("quote_qty") or 0),
                     float(f.get("fee") or 0), f.get("fee_asset"),
                     float(f.get("realized_pnl") or 0), bool(f.get("is_maker")),
                     str(f.get("ts") or _now()), leg, int(f["trade_id"])])
            after = con.execute("SELECT count(*) FROM fills").fetchone()[0]
            return int(after - before)
        finally:
            con.close()

    def record_risk(self, code: str, symbol: str, side: str, notional: float,
                    detail: dict | str, *, dry: bool = False) -> None:
        """记一条风控/过滤事件。

        🔴 `dry=True` ⇒ **不写事实表**，只落 `<state>/dry_events.jsonl`（DEF-20261031-10 ②，
        2026-11-01 补全）：`risk_events` 与 `open_event` 不同 —— 它天然**没有**
        `entry_order_id`（单本来就没下），所以不能用 `event_is_real()` 那条判据，
        必须由调用方显式传 `dry`。传错了的后果：dry 一轮后台账多一行，
        而 acceptance ② 要求"dry_run 一轮后台账任何表行数都不变"。
        """
        if dry:
            self._log_dry_event({"kind": "risk_event", "code": code, "symbol": symbol,
                                 "side": side, "notional": float(notional),
                                 "detail": (detail if isinstance(detail, str)
                                            else self._slim_json(detail, 2000))})
            return
        con = self._con()
        try:
            con.execute("INSERT INTO risk_events VALUES (?,?,?,?,?,?)",
                        [_now(), code, symbol, side, float(notional),
                         detail if isinstance(detail, str)
                         else self._slim_json(detail, 2000)])
        finally:
            con.close()

    def snapshot_account(self, *, equity: float, wallet: float, available: float,
                         unrealized: float, margin_used: float,
                         positions: list[dict], dry: bool = False) -> None:
        """账户 + 持仓快照。**保留历史**（C1 心跳、C8 白名单、日亏基准都读它）。

        🔴 `margin` 的口径 **2026-11-05 改了**（DEF-20261103-23）：旧实现写
        `|amt| × entry_price / leverage`（= 我们自己给 `positionInitialMargin` 的回退式），
        而交易所账户级的 `totalPositionInitialMargin` 是 **`Σ|notional|/lev`（按标记价）**
        ⇒ `Σ positions.margin` 与 `equity.margin_used` **结构上恒差**
        （后修期 1,010 个有持仓行的 ts 里只有 50 个在 ±0.01 内）。
        现在 `margin` 走 `margin_of_position()` 的交易所同口径，口径标记写 `margin_basis`，
        旧口径留 `margin_entry`（复盘/回测对照要用）。

        🔴 **每轮都要写持仓行**（2026-11-05，DEF-20261103-23 ①）：
        `margin_used > 0` 而 `positions` 0 行 = "这一轮的持仓结构不可回溯"，
        消费方（C4 半② / C8 / 复盘）也会把"没采"读成"没持仓"。早退/心跳路径
        （`magic._st_snapshot`）过去就显式传 `positions=[]` ⇒ 后修期 580/724 个 ts 没有持仓行。

        `dry=True` ⇒ **一行都不写**（演练态不污染心跳/权益曲线/日亏基准；见 DEF-20261031-10）。
        """
        if dry:
            return
        ts = _now()
        rows = []
        for p in positions:
            m, basis = margin_of_position(p)
            rows.append((ts, p.get("symbol"), float(p.get("amt") or 0),
                         float(p.get("entry_price") or 0), float(p.get("mark_price") or 0),
                         float(p.get("unrealized") or 0), float(p.get("leverage") or 1),
                         m, basis, margin_entry_of(p)))
        con = self._con()
        try:
            con.execute("INSERT INTO equity VALUES (?,?,?,?,?,?)",
                        [ts, float(equity), float(wallet), float(available),
                         float(unrealized), float(margin_used)])
            for r in rows:
                # 🔴 显式列名（不是 `INSERT INTO positions VALUES`）：表在加列（2026-11-05
                #    补 `margin_basis`/`margin_entry`），位置式插入会在加列当天静默错位。
                con.execute(
                    "INSERT INTO positions (ts, symbol, amt, entry_price, mark_price, "
                    "unrealized, leverage, margin, margin_basis, margin_entry) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)", list(r))
        finally:
            con.close()
        # 🔴 判据（DEF-20261103-23 ②）：账户级占用 vs 持仓行聚合。**不通过也要把账写下去**
        #    （否则一轮心跳失败会连带 C1 心跳判据变红 —— 见过的坑），但必须留痕：
        #    `risk_events.MARGIN_AGG_MISMATCH` 可统计、可告警、可被复盘读到。
        try:
            j = margin_aggregate_judge(margin_used, positions)
            if not j["ok"]:
                self.record_risk("MARGIN_AGG_MISMATCH", None, None, j["sum"], j)
        except Exception:                                          # noqa: BLE001
            pass                    # 判据自身出错不许阻断快照写入


    @staticmethod
    def _slim_json(obj, limit: int = 4000) -> str:
        """把 dict **结构化**压到 `limit` 字符内 —— 截断**列表**，绝不切断字符串。

        🔴 2026-11-01 实测缺陷（DEF-20261101-07 的配套）：旧写法是
        `json.dumps(detail)[:4000]` —— 直接切字符串 ⇒ 存进库的 detail **不是合法 JSON**
        （实测报 `Unterminated string starting at char 3994`）⇒ 人读不出、判据也读不出
        "到底哪 12 笔成交是孤儿"。对账明细的唯一价值就是**可读**，切坏了等于没有。

        策略：先砍长列表（保留前 N 条 + `_truncated` 计数），再退化为 `{"_truncated": true, "keys": [...]}`。

        🔴 2026-11-13（DEF-20261113-05）：**兜底路径也不许切字符串**。旧实现最后一行是
        `return head[:limit]`（以及非 dict 分支 `json.dumps(obj)[:limit]`）—— 只要 head
        本身超限，就又切出半句非法 JSON（同一族缺陷的最后一处）。现在两条兜底都只在
        **天然合法**的完整文档里选，选不出来就给常量 `{"_truncated":true}`。
        """
        if not isinstance(obj, dict):
            text = json.dumps(obj, ensure_ascii=False, default=str)
            if len(text) <= limit:
                return text
            head = json.dumps({"_truncated": True, "type": type(obj).__name__,
                               "n": (len(obj) if isinstance(obj, (list, tuple)) else None)},
                              ensure_ascii=False)
            return head if len(head) <= limit else '{"_truncated":true}'
        cur = dict(obj)
        orig_len = {k: len(v) for k, v in obj.items() if isinstance(v, list)}
        for n in (50, 20, 5, 1):
            text = json.dumps(cur, ensure_ascii=False, default=str)
            if len(text) <= limit:
                return text
            for k, v in list(cur.items()):
                if isinstance(v, list) and len(v) > n:
                    cur[k] = v[:n]
                    cur.setdefault("_truncated", {})[k] = orig_len.get(k, len(v)) - n
        head = json.dumps({"_truncated": True, "keys": sorted(cur)[:20],
                           "by_kind": cur.get("by_kind"), "checked": cur.get("checked")},
                          ensure_ascii=False, default=str)
        return head if len(head) <= limit else '{"_truncated":true}'

    def record_reconcile(self, *, zero_anomaly: bool, verdict: str, n_anomalies: int,
                         detail: dict | str) -> None:
        con = self._con()
        try:
            con.execute("INSERT INTO reconcile VALUES (?,?,?,?,?)",
                        [_now(), bool(zero_anomaly), verdict, int(n_anomalies),
                         detail if isinstance(detail, str) else self._slim_json(detail)])
        finally:
            con.close()

    def record_run(self, *, date: str, strategy: str, verdict: str, summary: dict | str,
                   seconds: float) -> bool:
        """一轮运行台账。返回是否真的写入。

        🔴 **只读/演练轮不写**（DEF-20261031-10，2026-11-01）：三个引擎都会把
        `dry_run=bool(dry_run or not exec_on)` 写进 summary；`ADATA_CRYPTO_EXEC != on`
        的轮次一律视为演练轮 ⇒ **一行不写**。
        为什么：`runs` 是"这天跑过什么"的事实，只读轮混进来会让 soak 的 14 天晋级判据
        在**完全不交易**的条件下满足（`soak._summary_dry` 只能事后打补丁，根因在写入口）。
        """
        if _summary_is_dry(summary) or not exec_enabled():
            return False
        con = self._con()
        try:
            con.execute("DELETE FROM runs WHERE date = ? AND strategy = ?", [date, strategy])
            con.execute("INSERT INTO runs VALUES (?,?,?,?,?,?)",
                        [date, strategy, verdict,
                         summary if isinstance(summary, str)
                         else self._slim_json(summary),
                         float(seconds), _now()])
            return True
        finally:
            con.close()

    # -- 事件仓（5m 事件策略，2026-10-24）-------------------------------------
    _EV_COLS = ("event_id, symbol, layer, entry_ts, entry_px, qty, notional, leverage, "
                "stop_px, arm_px, trail_px, max_high, entry_bar_ms, planned_exit_ms, "
                "hold_bars, last_judged_ms, exit_ts, exit_bar_ms, exit_px, exit_reason, "
                "pnl, fee, status, entry_order_id, exit_order_id, meta")

    #: 演练留痕文件名（**不是台账表**）：安全态/演练态的事件只落这里。
    DRY_LOG = "dry_events.jsonl"
    #: 滚动保留多少条（够回看最近几轮演练；台账不参与）
    DRY_LOG_MAX = 200

    def event_is_real(self, rec: dict) -> bool:
        """这条事件记录是不是**真下过单**的事实（DEF-20261031-10 的结构判据）。

        判据 = `entry_order_id` 有值。它在 `intraday.py` 里**只在 `place_order` 成功之后**
        才被填（`rec.update({"entry_order_id": o.get("orderId")})`），演练/安全态分支永远拿不到
        ⇒ "有交易所单号"是"有事实"的最短可信证据链，不依赖调用方自报 `dry_run`。
        再加一道 `ADATA_CRYPTO_EXEC == on`（与引擎同一个真值）。
        """
        return rec.get("entry_order_id") is not None and exec_enabled()

    def open_event(self, rec: dict) -> bool:
        """登记一笔事件仓（幂等：同 `event_id` 不重复插）。返回是否真的写进生产仓。

        🔴 **安全态零写入**（DEF-20261031-10，2026-11-01）：`EXEC=off` / `dry_run` 的轮次
        **事实仓一行都不写**，只往 `<state>/dry_events.jsonl` 追加一条 `dry=true` 的演练留痕。

        病根（原实现）：`intraday.py` 在 `if exec_on and not dry_run` **之外**调本函数 ⇒
        安全态每轮各多 1 行 `open`，`entry_px` 用的是 **bar 收盘价**（不是成交价）⇒
        ① 假 PnL 污染统计；② 占位压制真实开仓；③ EXEC 打开后对这批假仓产生**假出场**
        并永久 `-2022` 重试。把判据放在台账这一侧 ⇒ 将来任何新调用方都污染不了事实仓。
        """
        if not self.event_is_real(rec):
            self._log_dry_event(rec)
            return False
        con = self._con()
        try:
            n = con.execute("SELECT count(*) FROM intraday_positions WHERE event_id = ?",
                            [rec["event_id"]]).fetchone()[0]
            if n:
                return False
            con.execute(
                f"INSERT INTO intraday_positions ({self._EV_COLS}) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [rec["event_id"], rec["symbol"], rec["layer"], rec.get("entry_ts"),
                 float(rec["entry_px"]), float(rec["qty"]), float(rec["notional"]),
                 float(rec["leverage"]), float(rec["stop_px"]), float(rec["arm_px"]),
                 float(rec["trail_px"]),
                 None if rec.get("max_high") is None else float(rec["max_high"]),
                 int(rec["entry_bar_ms"]), int(rec["planned_exit_ms"]),
                 int(rec["hold_bars"]), None, None, None, None, None, None, None,
                 rec.get("status") or "open", rec.get("entry_order_id"), None,
                 self._slim_json(rec.get("meta") or {}, 2000)])
            return True
        finally:
            con.close()

    def _log_dry_event(self, rec: dict) -> None:
        """演练留痕（**JSONL 文件，不是台账表**）：写失败只告警，绝不阻断交易轮。

        🔴 2026-11-01 补 `kind` / `code` / `detail` / `side` / `notional`（c3 实测发现）：
        旧实现只持久化**事件仓**那几个字段（event_id/symbol/layer/entry_px），
        `record_risk(dry=True)` 传进来的 `kind`/`code`/`detail` **全被丢掉** ⇒
        `dry_events.jsonl` 里的 dry 风控事件分辨不出 code（`TARGET_ABSENT` 与 dry 开仓长得一样），
        判据只能看到"有一行"却说不清是什么。
        """
        try:
            path = self.path.parent / self.DRY_LOG
            line = json.dumps({"ts": _now(), "dry": True,
                               "why": "no real entry_order_id or EXEC!=on",
                               "kind": rec.get("kind"),
                               "code": rec.get("code"),
                               "detail": rec.get("detail"),
                               "side": rec.get("side"),
                               "notional": rec.get("notional"),
                               "event_id": rec.get("event_id"), "symbol": rec.get("symbol"),
                               "layer": rec.get("layer"),
                               "entry_px": rec.get("entry_px"),
                               "px_source": (rec.get("meta") or {}).get("px_source")},
                              ensure_ascii=False)
            lines = []
            if path.exists():
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            lines.append(line)
            path.write_text("\n".join(lines[-self.DRY_LOG_MAX:]) + "\n", encoding="utf-8")
        except Exception as e:                              # noqa: BLE001
            print(f"[warn] dry_events.jsonl 写入失败：{type(e).__name__}: {e}", file=sys.stderr)

    def update_event(self, event_id: str, **fields) -> None:
        """更新事件仓（白名单列；`max_high` 每轮滚动用它）。"""
        allow = {"max_high", "stop_px", "entry_px", "qty", "notional", "meta", "status",
                 "last_judged_ms"}
        sets, args = [], []
        for k, v in fields.items():
            if k not in allow:
                raise ValueError(f"update_event 不许改列 {k!r}")
            sets.append(f"{k} = ?")
            args.append(v)
        if not sets:
            return
        con = self._con()
        try:
            con.execute(f"UPDATE intraday_positions SET {', '.join(sets)} WHERE event_id = ?",
                        [*args, event_id])
        finally:
            con.close()

    def close_event(self, event_id: str, *, exit_ts: str, exit_bar_ms: int, exit_px: float,
                    exit_reason: str, pnl: float, fee: float | None = None,
                    exit_order_id: int | None = None) -> None:
        """平仓登记。`exit_ts` = **出厂决策 bar 的 open_time（ISO, UTC）**，
        `exit_bar_ms` 同值的毫秒数 —— 与回测 `ex_time` 同口径（"同标的下一笔 trig_time
        必须 > ex_time" 靠它判，而不是靠成交时刻）。实际成交时刻写在 `orders.result_ts`。"""
        con = self._con()
        try:
            con.execute(
                "UPDATE intraday_positions SET exit_ts = ?, exit_bar_ms = ?, exit_px = ?, "
                "exit_reason = ?, pnl = ?, fee = ?, exit_order_id = ?, status = 'closed' "
                "WHERE event_id = ?",
                [exit_ts, int(exit_bar_ms), float(exit_px), str(exit_reason), float(pnl),
                 None if fee is None else float(fee), exit_order_id, event_id])
        finally:
            con.close()

    def open_events(self) -> list[dict]:
        con = self._con()
        try:
            cur = con.execute(
                f"SELECT {self._EV_COLS} FROM intraday_positions "
                "WHERE status = 'open' ORDER BY entry_ts").fetchall()
            cols = [c.strip() for c in self._EV_COLS.split(",")]
            return [dict(zip(cols, r)) for r in cur]
        finally:
            con.close()

    def events(self, *, status: str | None = None, limit: int = 50) -> list[dict]:
        con = self._con()
        try:
            q = f"SELECT {self._EV_COLS} FROM intraday_positions"
            args: list = []
            if status:
                q += " WHERE status = ?"
                args.append(status)
            q += " ORDER BY entry_ts DESC LIMIT ?"
            args.append(int(limit))
            cols = [c.strip() for c in self._EV_COLS.split(",")]
            return [dict(zip(cols, r)) for r in con.execute(q, args).fetchall()]
        finally:
            con.close()

    def event_summary(self) -> dict:
        """事件仓汇总（报告/健康用）：开仓/平仓数、胜率、累计 pnl、分层计数。"""
        con = self._con()
        try:
            n_open, n_closed, pnl, win = con.execute(
                "SELECT count(*) FILTER (WHERE status='open'), "
                "count(*) FILTER (WHERE status='closed'), "
                "coalesce(sum(pnl) FILTER (WHERE status='closed'), 0), "
                "count(*) FILTER (WHERE status='closed' AND pnl > 0) "
                "FROM intraday_positions").fetchone()
            by_layer = con.execute(
                "SELECT layer, count(*), count(*) FILTER (WHERE status='open'), "
                "coalesce(sum(pnl), 0) FROM intraday_positions GROUP BY 1 ORDER BY 1").fetchall()
            return {"n_open": int(n_open), "n_closed": int(n_closed),
                    "pnl_closed": round(float(pnl), 4),
                    "win_rate": round(float(win) / n_closed, 4) if n_closed else None,
                    "by_layer": [{"layer": r[0], "n": int(r[1]), "n_open": int(r[2]),
                                  "pnl": round(float(r[3]), 4)} for r in by_layer]}
        finally:
            con.close()

    # -- 读取（对账/报告用）----------------------------------------------------
    def recent_orders(self, since_ts: str | None = None) -> list[dict]:
        con = self._con()
        try:
            q = ("SELECT client_order_id, exch_order_id, symbol, side, status, qty, price, "
                 "px_source, reduce_only, intent_ts, signal_px, leg FROM orders")
            args: list = []
            if since_ts:
                q += " WHERE intent_ts >= ?"
                args.append(since_ts)
            cols = ["client_order_id", "exch_order_id", "symbol", "side", "status", "qty",
                    "price", "px_source", "reduce_only", "intent_ts", "signal_px", "leg"]
            return [dict(zip(cols, r)) for r in con.execute(q, args).fetchall()]
        finally:
            con.close()

    def fills_since(self, since_ts: str | None = None) -> list[dict]:
        con = self._con()
        try:
            q = ("SELECT trade_id, exch_order_id, client_order_id, symbol, side, price, qty, "
                 "fee, ts, leg FROM fills")
            args: list = []
            if since_ts:
                q += " WHERE ts >= ?"
                args.append(since_ts)
            cols = ["trade_id", "exch_order_id", "client_order_id", "symbol", "side",
                    "price", "qty", "fee", "ts", "leg"]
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

    def first_equity(self) -> dict | None:
        """**最早一次**账户快照（`ORDER BY ts ASC`）。

        🔴 为什么单独要它（2026-11-04，DEF-20261103-22 ①）：`local_equity()` 的算式是
        「**基线 + Σ流水**」（`account.wallet_from_flows`），这个式子的基线**必须是流水累计的
        起点** = **最早**那条快照的 wallet。用 `last_equity()`（= 最近）当代入点，等于把
        "已经含这些流水的钱包"再加一遍流水 ⇒ **全部历史净流水被重复计入**。

        实测（2026-11-04，容器内只读）：
        `最近钱包 5160.2879 + 净流水 136.8210 = 5297.1089` —— 与对账报的 `local` **一位不差**，
        而正确值（最早 5000.0 + 136.8210）= 5136.8210。

        ⚠️ `last_equity()` 的语义**不动**：它服务于"心跳 / 日亏基准 / 最近读数"那类消费者。
        """
        con = self._con()
        try:
            r = con.execute(
                "SELECT ts, equity, wallet, available, unrealized, margin_used "
                "FROM equity ORDER BY ts ASC LIMIT 1").fetchone()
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
                "funding_rows": con.execute("SELECT count(*) FROM funding").fetchone()[0],
            }
        finally:
            con.close()

    # -- 资金费（DEF-20261031-15：回测计、实盘必须也计）------------------------
    def record_funding(self, rows: list[dict]) -> int:
        """资金费流水写入（交易所 `/fapi/v1/income` 的 `incomeType=FUNDING_FEE` 行）。

        去重键 = `(symbol, tran_id)`；交易所不给 `tran_id` 时退化 `(symbol, ts, amount)`。
        返回**实际新增**行数（调用侧要读回核对 —— 写库路径不许只信返回值）。

        ⚠️ 只入账 `FUNDING_FEE`；其它 income 类型（COMMISSION / REALIZED_PNL …）口径未定
        ⇒ 显式跳过并计数，**不许悄悄混进资金费合计**。
        """
        if not rows:
            return 0
        con = self._con()
        try:
            before = con.execute("SELECT count(*) FROM funding").fetchone()[0]
            skipped = 0
            for r in rows:
                itype = str(r.get("incomeType") or r.get("income_type") or "FUNDING_FEE").upper()
                if itype != "FUNDING_FEE":
                    skipped += 1
                    continue
                sym = str(r.get("symbol") or "")
                tid = r.get("tranId", r.get("tran_id"))
                amount = float(r.get("income") or r.get("amount") or 0)
                # 🔴 时间戳三级回落（2026-11-04 修，DEF-20261104-05 ②）：
                #    原来只认 `time_iso` / `ts`，而 Binance `/fapi/v1/income` 的字段叫
                #    **`time`（毫秒整数）** ⇒ 真实流水走到 `_now()` 分支，**每一行都被写成
                #    "此刻"**（31 行同一个 ts）。而 `funding` 表**只增不改**（不许 DELETE）
                #    ⇒ 时间维度一旦写错就永久错、无法按日/按窗口归因。
                #    这也是"字段名不匹配 ⇒ 静默退化"这一类（同 DEF-20261031-16 的 margin 恒 0）。
                ts = str(r.get("time_iso") or r.get("ts")
                         or _iso_from_ms(r.get("time")) or _now())
                if tid is not None:
                    q = ("INSERT INTO funding SELECT ?,?,?,?,?,?,? WHERE NOT EXISTS "
                         "(SELECT 1 FROM funding WHERE symbol = ? AND tran_id = ?)")
                    args = [sym, ts, amount, r.get("asset"), itype, int(tid),
                            self._slim_json(r, 1000), sym, int(tid)]
                else:
                    q = ("INSERT INTO funding SELECT ?,?,?,?,?,?,? WHERE NOT EXISTS "
                         "(SELECT 1 FROM funding WHERE symbol = ? AND ts = ? AND amount = ?)")
                    args = [sym, ts, amount, r.get("asset"), itype, None,
                            self._slim_json(r, 1000), sym, ts, amount]
                con.execute(q, args)
            after = con.execute("SELECT count(*) FROM funding").fetchone()[0]
            self.last_funding_skipped = skipped
            return int(after - before)
        finally:
            con.close()

    def record_transfers(self, rows: list[dict]) -> int:
        """转账/划转流水写入（交易所 `/fapi/v1/income` 的 `incomeType=TRANSFER` 行）。

        ## 口径（与 `funding` 同规格，但**去重键不同**）
        * 符号 = 交易所原值（`+` = 入账 / `−` = 出账）；
        * 只入账 `TRANSFER`，其它类型显式跳过并计数（口径没定就别混进来）；
        * 🔴 **去重键 = `(ts, amount)`**，不用 `tran_id`：实测交易所 TRANSFER 行的
          `tranId` **恒为 0**（3 笔全 0）⇒ 拿它当唯一键会让不同笔互相覆盖。
        * 返回**实际新增**行数（调用侧必须读回核对 —— 写库路径不许只信返回值）。
        """
        if not rows:
            return 0
        con = self._con()
        try:
            before = con.execute("SELECT count(*) FROM transfers").fetchone()[0]
            skipped = 0
            for r in rows:
                itype = str(r.get("incomeType") or r.get("income_type") or "TRANSFER").upper()
                if itype != "TRANSFER":
                    skipped += 1
                    continue
                sym = str(r.get("symbol") or "")
                amount = float(r.get("income") or r.get("amount") or 0)
                ts = str(r.get("time_iso") or r.get("ts")
                         or _iso_from_ms(r.get("time")) or _now())
                tid_raw = r.get("tranId", r.get("tran_id"))
                try:
                    tid = int(tid_raw) if tid_raw not in (None, "", "0", 0) else 0
                except (TypeError, ValueError):
                    tid = 0
                con.execute(
                    "INSERT INTO transfers SELECT ?,?,?,?,?,?,? WHERE NOT EXISTS "
                    "(SELECT 1 FROM transfers WHERE ts = ? AND amount = ?)",
                    [sym, ts, amount, r.get("asset"), itype, tid,
                     self._slim_json(r, 1000), ts, amount])
            after = con.execute("SELECT count(*) FROM transfers").fetchone()[0]
            self.last_transfers_skipped = skipped
            return int(after - before)
        finally:
            con.close()

    def transfers_total(self, *, since_ts: str | None = None) -> float:
        """累计转账（USDT；符号口径 = 交易所：`+` 入账、`−` 出账）。

        ⚠️ `since_ts` 是**基线窗口**的用法：`local_equity()` 的基线钱包（最早快照的 wallet）
        **已经包含基线之前的所有流水**（实测：基线 5000.0 = 转账 5000.95036267 − 早期 BTC 亏 0.95036267）
        ⇒ 只有 `ts > 基线` 的转账才允许再计入，否则重复。
        """
        con = self._con()
        try:
            q = "SELECT coalesce(sum(amount), 0) FROM transfers WHERE 1=1"
            args: list = []
            if since_ts:
                q += " AND ts >= ?"
                args.append(since_ts)
            return float(con.execute(q, args).fetchone()[0])
        finally:
            con.close()

    def funding_total(self, *, symbol: str | None = None,
                      since_ts: str | None = None) -> float:
        con = self._con()
        try:
            q = "SELECT coalesce(sum(amount), 0) FROM funding WHERE 1=1"
            args: list = []
            if symbol:
                q += " AND symbol = ?"
                args.append(symbol)
            if since_ts:
                q += " AND ts >= ?"
                args.append(since_ts)
            return float(con.execute(q, args).fetchone()[0])
        finally:
            con.close()

    def wallet_flows(self, *, since_ts: str | None = None) -> dict:
        """**本地流水的四项合计**（`account.wallet_from_flows()` 的输入，DEF-20261031-15/06）。

        · `realized_pnl` = Σ `fills.realized_pnl`（交易所回填的已实现盈亏）
        · `commission`   = Σ `fills.fee`
        · `funding`      = Σ `funding.amount`（`+` 收 / `−` 付）
        · `transfers`    = Σ `transfers.amount`（`+` 入账 / `−` 出账；**2026-11-04 新增**）

        全都是**本地台账里的数** —— 这条是权益维度"本地一侧"的唯一数据来源，
        不许拿交易所 `account()` 的读数冒充（那样就回到自比自的假绿）。

        ⚠️ `since_ts` 用于**基线窗口**：基线钱包已含基线之前的全部流水 ⇒ 只累计基线之后的四项，
        否则重复计入（实测：不套窗口会多算早期 BTC 那笔 −0.95036267）。
        """
        con = self._con()
        try:
            q = ("SELECT coalesce(sum(realized_pnl), 0), coalesce(sum(fee), 0), count(*) "
                 "FROM fills")
            args: list = []
            if since_ts:
                q += " WHERE ts >= ?"
                args.append(since_ts)
            pnl, fee, n = con.execute(q, args).fetchone()
            return {"realized_pnl": float(pnl), "commission": float(fee),
                    "funding": self.funding_total(since_ts=since_ts),
                    #: 2026-11-04：转账/划转（`+` 入账 / `−` 出账），testnet 资金重置与主网充值提现同表
                    "transfers": self.transfers_total(since_ts=since_ts),
                    "n_fills": int(n)}
        finally:
            con.close()

    # -- 历史脏行识别（DEF-20261031-10 ④：**只识别、只标注，不删改**）----------
    def identify_synthetic_events(self) -> dict:
        """找出事件仓里**没有真实成交支撑**的行（历史污染），返回明细 + 清理命令。

        🔴 **台账是事实，本函数绝不删改任何行**（老板口径：历史脏行只标注、不删）。
        判据（三条独立证据，任一命中即"疑似演练行"）：

        ① `entry_order_id IS NULL` —— 真下过单必有交易所单号（最短可信证据链）；
        ② `meta.px_source` 以 `bar.close` 开头 —— 演练态入场价来自 bar 收盘价；
        ③ `entry_order_id` 在 `orders` 表里查不到对应 `exch_order_id` —— 下单意向没落地。

        命中行的清理命令（**交老板在生产模式里执行**，我不执行）写在返回值的 `cleanup_cmds`。
        """
        con = self._con()
        try:
            rows = con.execute(
                "SELECT event_id, symbol, layer, entry_ts, entry_px, status, entry_order_id, "
                "meta FROM intraday_positions ORDER BY entry_ts").fetchall()
            known_oids = {str(r[0]) for r in con.execute(
                "SELECT exch_order_id FROM orders WHERE exch_order_id IS NOT NULL").fetchall()}
            total = len(rows)
        finally:
            con.close()
        bad: list[dict] = []
        for event_id, symbol, layer, entry_ts, entry_px, status, oid, meta in rows:
            reasons = []
            if oid is None:
                reasons.append("no_entry_order_id")
            m = {}
            if meta:
                try:
                    m = json.loads(meta) if isinstance(meta, str) else dict(meta)
                except (ValueError, TypeError):
                    m = {}
            src = str(m.get("px_source") or "")
            if src.startswith("bar.close"):
                reasons.append(f"px_source={src}")
            if oid is not None and str(oid) not in known_oids:
                reasons.append(f"order_id={oid}_not_in_orders")
            if reasons:
                bad.append({"event_id": event_id, "symbol": symbol, "layer": layer,
                            "entry_ts": entry_ts, "entry_px": entry_px, "status": status,
                            "reasons": reasons})
        ids = [b["event_id"] for b in bad]
        return {
            "total_events": total,
            "synthetic_events": len(bad),
            "events": bad,
            "cleanup_cmds": ([
                "# ⚠️ 台账是事实：以下命令**由老板在生产模式里执行**，不自动运行。",
                "# 先归档再删（保留证据），确认无误后分两步：",
                f"#   1) git-free 备份：cp /state/ledger.duckdb /state/ledger.duckdb.bak-$(date +%F)",
                "#   2) 用 Python 逐条标注（不删行）：给 intraday_positions 加 meta 标记",
                "#      UPDATE intraday_positions SET meta = json_merge_patch(meta, "
                '\'{"synthetic": true}\') WHERE event_id IN (...)',
            ] if ids else []),
            "event_ids": ids,
        }


def margin_of_position(p: dict) -> tuple[float, str]:
    """持仓的**保证金占用** + 口径标记 —— 单一实现（DEF-20261103-23，2026-11-05）。

    ## 为什么口径改了（原来的「开仓锁定量」是**我们自己的回退式**，不是交易所口径）

    旧实现：`margin = |amt| × entry_price / leverage`（"开仓时锁定量"）。
    它是 `positionInitialMargin` 的**回退式** —— 因为 `/fapi/v2/positionRisk` 的
    `positionInitialMargin` 字段在**全仓和逐仓下都恒为 null**（2026-11-04 实测：`marginType=cross`
    ⇒ null；2026-11-05 实测：`marginType=isolated` ⇒ 仍然 null）。所以整张表的 `margin`
    一直是回退值，`Σ positions.margin` 与 `equity.margin_used` 恒对不上（后修期 1,010 个
    有持仓行的 ts 里只有 50 个落在 ±0.01，其余差到 670）。

    ## 交易所的真实口径（2026-11-05 实测，bit 级吻合）

    | 端点 | 字段 | 值 |
    |:--|:--|:--|
    | `/fapi/v2/account` | `totalPositionInitialMargin` | `276.30170553` |
    | `/fapi/v2/account` | `positions[0].positionInitialMargin` | `276.30170553`（**有值**） |
    | `/fapi/v2/account` | `positions[0].notional` / `leverage` | `-828.90510000` / `3` ⇒ `276.3017000` |
    | `/fapi/v2/positionRisk` | `positionInitialMargin` | **null** |

    ⇒ **账户级占用 = Σ(该持仓 `notional` 的绝对值 ÷ 杠杆)**，而 `notional = mark × amt`
    ⇒ 它是**按标记价**算的占用量，**不是**按开仓价锁定的量（实测同一时刻 entry 式
    `2307×0.3443008529606/3 = 264.77` vs 交易所 `276.30`）。
    ⇒ 要让 `Σ positions.margin == equity.margin_used`，持仓行就必须用**这同一档**。

    ## 优先级（每档都有来源，不许猜）

    1. `margin` / `position_initial_margin` / `positionInitialMargin` > 0 ⇒ **交易所原值**；
    2. `notional` 在手（`/fapi/v2/positionRisk` 与 `/fapi/v2/account` 都带）⇒ `|notional| / leverage`；
    3. 只有标记价 ⇒ `|amt| × mark_price / leverage`；
    4. 连标记价都没有 ⇒ `|amt| × entry_price / leverage`（**旧口径**，仅作最后兜底）；
    5. 都不是 ⇒ `0.0` + 口径 `zero`（**可见**，会进 `margin_aggregate_judge` 判红）。

    返回值第二项 = 口径标记，写进 `positions.margin_basis`。
    """
    raw = p.get("margin")
    if raw is None:
        raw = p.get("position_initial_margin", p.get("positionInitialMargin"))

    def _num(v) -> float | None:
        try:
            if v is None or v == "":
                return None
            x = float(v)
        except (TypeError, ValueError):
            return None
        return x if x == x and abs(x) != float("inf") else None

    m = _num(raw)
    if m is not None and m > 0:
        return m, "exchange"
    try:
        amt = abs(_num(p.get("amt")) or 0.0)
        lev = _num(p.get("leverage")) or 1.0
        lev = lev if lev > 0 else 1.0
        notional = _num(p.get("notional"))
        mark = _num(p.get("mark_price")) or 0.0
        entry = _num(p.get("entry_price")) or 0.0
    except (TypeError, ValueError):                                # pragma: no cover
        return 0.0, "zero"
    if notional is not None and abs(notional) > 0:
        return abs(notional) / lev, "notional_over_lev"
    if amt > 0 and mark > 0:
        return amt * mark / lev, "mark_over_lev"
    if amt > 0 and entry > 0:
        return amt * entry / lev, "entry_over_lev"
    return 0.0, "zero"


def margin_entry_of(p: dict) -> float:
    """**旧口径**（开仓价锁定量 `|amt| × entry_price / leverage`），写进 `positions.margin_entry`。

    为什么留着：口径从"开仓锁定量"改成"交易所占用"（见 `margin_of_position`）之后，
    复盘/回测对照用的仍然是旧的那一档（`apps/strategy_rs` 的 `pf.positions[*].margin` 就是
    开仓锁定量）⇒ **改口径不许把旧值丢掉**，否则两个口径都算不出来。
    """
    try:
        amt = abs(float(p.get("amt") or 0))
        px = float(p.get("entry_price") or 0)
        lev = float(p.get("leverage") or 1) or 1.0
    except (TypeError, ValueError):
        return 0.0
    return amt * px / lev


def _margin_of(p: dict) -> float:
    """兼容壳（老调用方/老测试用）：只取值，不带口径。**新代码用 `margin_of_position()`**。"""
    return margin_of_position(p)[0]


#: 账户级占用与持仓行聚合的**判据容差**（DEF-20261103-23 acceptance ①：`|diff| <= 0.01`）。
#: 🔴 这个 0.01 **不是**从对账容差里搬来的，也不许为了"让它变绿"去调 ——
#: 修完之后两侧来自**同一次交易所响应**（`/fapi/v2/account` 的 `totalPositionInitialMargin`
#: 与 `positions[].positionInitialMargin` 在实测里逐位相等），所以 0.01 是**宽松**的。
MARGIN_AGG_TOL = 0.01


def margin_aggregate_judge(margin_used, positions: list[dict] | None, *,
                           tol: float = MARGIN_AGG_TOL) -> dict:
    """**判据**：`equity.margin_used`（账户级）vs `Σ 持仓行 margin`（明细聚合）。

    DEF-20261103-23 ②：「构造"账户级占用 > 0 但持仓行为空"的输入 ⇒ **判绿前必须先判红**」。
    这个函数就是那个判据本体（纯函数，不写库），`snapshot_account()` 每轮调用它，
    不通过就往 `risk_events` 写一条 `MARGIN_AGG_MISMATCH`（**可见、可统计**，且不阻断写账）。

    返回 `{"ok", "sum", "diff", "n_pos", "sum_entry", "basis", "note"}`。
    `diff = Σ - margin_used`（正 = 明细多记，负 = 明细少记/漏记）。
    """
    used = 0.0
    try:
        used = float(margin_used or 0.0)
    except (TypeError, ValueError):
        used = 0.0
    def _amt_of(p: dict) -> float:
        try:
            return abs(float(p.get("amt") or 0))
        except (TypeError, ValueError):
            return 0.0

    rows = [p for p in (positions or []) if _amt_of(p) > 0]
    total = 0.0
    total_entry = 0.0
    basis: dict[str, int] = {}
    for p in rows:
        m, b = margin_of_position(p)
        total += m
        total_entry += margin_entry_of(p)
        basis[b] = basis.get(b, 0) + 1
    diff = total - used
    ok = abs(diff) <= float(tol)
    note = ""
    if not ok:
        if used > tol and not rows:
            note = (f"账户级占用 {used:.6f} 但持仓行 **0 行** ⇒ 本轮持仓没落库"
                    f"（早退/心跳路径漏写 / positionRisk 取数失败）")
        elif used <= tol and rows:
            note = f"账户级占用 {used:.6f} 但持仓行有 {len(rows)} 行（Σ={total:.6f}）"
        else:
            note = (f"账户级占用 {used:.6f} vs 明细聚合 {total:.6f}（差 {diff:+.6f}）"
                    f"；口径 {basis}")
    return {"ok": ok, "sum": total, "diff": diff, "n_pos": len(rows),
            "sum_entry": total_entry, "basis": basis, "note": note,
            "tol": float(tol), "margin_used": used}



def default_path() -> Path:
    """台账位置：`<state>/ledger.duckdb`（state 缺省 `/state`，本机可用 `ADATA_STATE_DIR` 覆盖）。"""
    st = os.environ.get("ADATA_STATE_DIR") or "/state"
    return Path(st) / "ledger.duckdb"


def main(argv: list[str] | None = None) -> int:
    """台账自检 CLI（只读）：`python -m live_crypto.ledger --audit-dirty`。

    用途（DEF-20261031-10 ④）：把"历史污染行"列出来供**人工**处置。
    本命令**从不**删改台账（`read_only=True` 打开）。
    """
    import argparse                                        # noqa: PLC0415
    import duckdb                                          # noqa: PLC0415

    ap = argparse.ArgumentParser(prog="live_crypto.ledger",
                                 description="台账只读自检（脏行识别 / 资金费合计）")
    ap.add_argument("--state-dir", default=None)
    ap.add_argument("--audit-dirty", action="store_true", help="列疑似演练事件行（不删改）")
    ap.add_argument("--funding", action="store_true", help="打印累计资金费")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    path = (Path(a.state_dir) / "ledger.duckdb") if a.state_dir else default_path()
    if not path.exists():
        print(f"台账不存在：{path}", file=sys.stderr)
        return 2
    # ⚠️ 顺序要紧：`Ledger` 用**读写**连接（`_con()` 要跑 DDL 迁移），
    #    与 read_only 连接**不能并存**（DuckDB 同进程不同配置直接拒）。
    #    ⇒ 脏行识别先做（自带连接，用完关），再做只读的统计/资金费。
    if a.audit_dirty:
        res = Ledger(path).identify_synthetic_events()
        if a.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(f"事件仓 {res['total_events']} 行，疑似演练行 "
                  f"{res['synthetic_events']} 行（**不删改，仅标注**）")
            for b in res["events"][:50]:
                print(f"  - {b['event_id']} {b['symbol']}/{b['layer']} "
                      f"entry_ts={b['entry_ts']} status={b['status']} "
                      f"reasons={','.join(b['reasons'])}")
            for ln in res["cleanup_cmds"]:
                print(ln)
    con = duckdb.connect(str(path), read_only=True)
    try:
        if a.funding:
            try:
                tot = float(con.execute(
                    "SELECT coalesce(sum(amount), 0) FROM funding").fetchone()[0])
                n = int(con.execute("SELECT count(*) FROM funding").fetchone()[0])
                print(f"累计资金费 {tot:+.6f}（{n} 条流水）")
            except Exception as e:                          # noqa: BLE001
                print(f"资金费表不可用：{type(e).__name__}: {e}", file=sys.stderr)
                return 1
        if not (a.funding or a.audit_dirty):
            print(f"台账：{path}")
            print(json.dumps(_stats_of(con), ensure_ascii=False))
    finally:
        con.close()
    return 0


def _stats_of(con) -> dict:
    """只读连接上的表行数（`Ledger.stats()` 的只读版，供 CLI 用）。"""
    out: dict[str, int] = {}
    for t in ("orders", "fills", "equity", "risk_events", "reconcile", "runs",
              "intraday_positions", "funding"):
        try:
            out[t] = int(con.execute(f"SELECT count(*) FROM {t}").fetchone()[0])
        except Exception:                                   # noqa: BLE001
            out[t] = -1
    return out


if __name__ == "__main__":
    raise SystemExit(main())
