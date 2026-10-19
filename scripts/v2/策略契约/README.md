# 策略层契约（P0 · 2026-10-19）

> 三份跨层凭证：`OrderIntent`（策略→撮合）、`Fill`（撮合→账户）、`AccountSnapshot`（账户→策略/风控）。
> 正本声明 = `schemas.json`；校验逻辑 = `契约校验.py`；背景与路线 = 评估报告
> `工作区\策略层架构调整_20261019\策略层架构评估_20261019.md`。
>
> **P0 不改变任何现有行为**：三个契约都是"现有产物的超集"，只用于 P1 的等价映射与 P2 的风控层。

## 为什么需要它

现状（2026-10-19 实测）：

- 策略下发给引擎的是**决策/目标**（`action+qty|frac+prio`），没有订单类型/有效期/部分成交/撤单/回报
  —— 图里的「执行（订单全过程）」实际是「按 bar 近似整笔成交」；
- 账户回传给策略走的是**两遍管线 + 冻结参考态**（幻想试跑产物），不是通道；
- 三域 state 三件套 **schema 互不相同**（仅 6 列共有），实盘台账又是第四套。

⇒ 先把"跨层凭证长什么样"钉死，后面每一步才有判据。

## 三份契约

| 契约 | 方向 | 关键字段 | 必填 |
|:--|:--|:--|:--|
| `OrderIntent` | 策略 → 撮合 | `strategy_id / domain / decision_ts / ts_code / side / intent` + `qty\|notional\|frac` 三选一 | 7 项 |
| `Fill` | 撮合 → 账户 | `order_id / decision_ts / ts_code / side / status`；`filled` 需 qty·price·fill_ts，`rejected` 需原因 | 6 项 |
| `AccountSnapshot` | 账户 → 策略/风控 | `as_of / domain / cash / equity / positions[]` | 6 项 |

### `intent` 是域语义开关（最重要的一个字段）

| domain | intent 只能是 | 含义 |
|:--|:--|:--|
| `ashare` / `etf` | `edge` | 买卖边沿：只做多，`sell` = 减多头 |
| `crypto` / `fut` | `target` | 目标方向：`buy` = 持多 / `sell` = 持空 |

这条**不是新发明**，是把 `engine_crypto.rs:19-31` 与 `engine_fut.rs:991` 的既有语义写进契约。
校验器会拒掉"A股发 target / 加密发 edge"这种域错配（负例 2 条）。

### `frac` 三域语义不同（契约只查不变量，不替引擎解释）

| domain | frac 含义 | 证据 |
|:--|:--|:--|
| `ashare`/`etf` | 可用现金比例 | `engine.rs:394-410` |
| `crypto` | **保证金**比例（仓位 = 保证金 × 杠杆 / 价） | `engine_crypto.rs:1388-1442` |
| `fut` | 占**可用资金**比例作保证金 | `engine_fut.rs:1096-1100` |

## 与现有产物的映射（P1 用这张表做等价映射）

| 契约字段 | 现有来源 | 备注 |
|:--|:--|:--|
| `OrderIntent.decision_ts` | `decisions_final.parquet.time` | — |
| `OrderIntent.ts_code` | `.ts_code` | A股 ts_code / 加密 symbol / 期货合约 |
| `OrderIntent.side` | `.action`（buy/sell） | 直接映射 |
| `OrderIntent.qty` / `frac` / `prio` | 同名列（可选列缺失即 null） | `frac` 是契约 v5 可选列 |
| `OrderIntent.reduce_only` | `.reduce_only` | 缺列 = false |
| `OrderIntent.step` | `.step` | ⚠️ 两遍路径当前**可能丢该列**（`managed.py:805-816`），P1 需先验证 |
| `OrderIntent.intent` | 由 `domain` 推导 | ashare/etf→edge，crypto/fut→target |
| `Fill` | 引擎 `trades.parquet` + `rejects` | `status` 由落点决定：成交表→filled、拒单表→rejected |
| `AccountSnapshot` | `state` 三件套 / `live.duckdb` 台账 | `source=engine\|ledger` 区分 |

## 用法

```bat
:: 自检（21 负例 + 7 正例；判据能红）
%E:\A-data\.venv\Scripts\python.exe% scripts\v2\策略契约\契约校验.py --self-test --verbose

:: 校验单个对象 / JSONL
python scripts\v2\策略契约\契约校验.py --kind order_intent --json-file 某单.json
python scripts\v2\策略契约\契约校验.py --kind fill --json-lines 某批.jsonl --json
```

退出码：`0` 通过 / `1` 校验失败 / `2` 用法错 / `3` 内部错（与全项目 CLI 契约一致）。

## 边界（写死，避免被"统一"冲昏）

1. **不合并三域口径** —— `crates\sim_core\src\lib.rs:7-14` 明写三套口径并列且互斥，
   有"纯 A 股篮子套上加密规则、回测成功但全错"的事故背书。
2. **账户层统一的是接口，不是实现** —— 回测账户是模拟会计（算费用/滑点/T+1），
   实盘账户是事实台账（`fills.fee` 人工录入，`apps\live\cli.py:283`），物理上不该合并。
3. **不引入订单簿级撮合**，**不接券商接口**（`ExecPort` 只预留插槽）。
