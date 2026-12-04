# -*- coding: utf-8 -*-
r"""Binance **U 本位合约（USDⓈ-M Futures）私有端点客户端** —— 交易通道原语。

工作区原型：`工作区\加密实盘通道_20261023\`。**不做策略、不做调度、不落库**，
只提供"把一笔意图可靠地送到交易所、把交易所的真值可靠地拿回来"这两件事。

## 0. 复用哪一层（不许另写 HTTP 栈）

继承 `scripts\v2\_cryptosrc.HttpClient`（2026-10-23 实测，见下），**复用**它的：

| 复用项 | 值 / 行为 | 出处 |
|:--|:--|:--|
| 代理纪律 | `Session().trust_env = False` + 显式 `ADATA_CRYPTO_PROXY`（缺省 `http://127.0.0.1:7897`） | `_cryptosrc.resolve_proxy()` |
| 有界重试 / 墙钟预算 | 3 次、退避 (0.5,1.5,4.0)、超预算抛 `CryptoBudgetError` | `HttpClient.get_json` |
| weight 令牌桶 | 2400/min × 0.75 安全系数、突发 6s、跨进程共享 | `_cryptosrc.WeightBucket` |
| 封禁处理 | 429/418/`-1003` ⇒ 解析 `banned until` ⇒ **全局**退避（同机共享） | `HttpClient._register_ban/_wait_ban` |
| 响应头校准 | `X-MBX-USED-WEIGHT-1M` 回填令牌桶 | `HttpClient._note_weight` |

**只补它没有的两件事**：① 非 GET 方法（`POST`/`DELETE`，签名后必须**原样发送**已签名串）；
② 端点真实 weight 表（基类对非 klines 一律按 1 记，`openOrders` 无 symbol 实际是 **40**）。

> ⚠️ 刻意**不**把私有响应写进公共原始层（`D:\A-data\raw`）：那里是"源原样字节"的公共数据树，
> 账户/成交属于**账本事实**，应落在实盘台账（`apps\live`）或工作区，不进公共原始层。
> 需要审计留痕时由调用方自己落盘（本模块 `raw_domain` 缺省为空 = 不落）。

## 1. 为什么先选 HMAC-SHA256，而不是 Ed25519（决策 + 依据 + 何时该换）

- **官方主路径就是 HMAC**：futures 文档的「SIGNED Endpoint Examples for POST /fapi/v1/order」主例即
  HMAC-SHA256，`totalParams` 作 value、`secretKey` 作 key，签名**不区分大小写**、必须放在最后。
  <https://developers.binance.com/docs/derivatives/usds-margined-futures/general-info>（2026-10-23 取回原文）
- **零额外依赖**：`hmac`/`hashlib` 是标准库。RSA/Ed25519 需要 `cryptography`（本仓 `.venv` 未装，实测
  `import cryptography` 失败）或 `openssl` 子进程；14 天 testnet 演练不值得为此增加运维面。
- **可观测性更好**：HMAC 串可被任何语言/openssl 五行复算 —— 我在 `selftest.py` 里正是用
  `openssl dgst -sha256 -hmac` 与手写 ipad/opad 两条**独立实现**对拍，出分歧能立刻定位。
- ⚠️ **何时必须换**：HMAC 是**对称**的 —— secret 既能签名也能被拿去伪造，一旦服务器被攻破
  （本系统要部署到腾讯云轻量服务器），拿到 secret 就等于拿到签名权。上**真金**前应换
  RSA(PKCS#8)/Ed25519（私钥不出机器、只上传公钥）。
  **未查证项**：U 本位 futures 侧我**只在文档里见到 HMAC 与 RSA 两套原文示例**；
  「Ed25519」在**现货**官方文档明确支持（`binance-spot-api-docs/rest-api.md`："We support HMAC, RSA,
  and Ed25519 keys"），futures 侧没找到对应段落 ⇒ **切换前必须在 testnet 实测一次**
  （错误码 `-4056 INVALID_API_KEY_TYPE` / `-4057 INVALID_RSA_PUBLIC_KEY` 表明确有 key type 之分）。
  换算法时只需替换 `sign_payload()`，其余（信任链/幂等/对账）不变。

## 2. 时间同步（2026-10-23 实测，别用 exchangeInfo 的 serverTime）

官方口径：`timestamp` 必填；服务端判定 `timestamp < serverTime + 1000 && serverTime - timestamp <= recvWindow`
⇒ **未来方向只容忍 1 秒**，过去方向容忍 `recvWindow`（缺省 5000，**上限 60000**）。

本机实测（走 Clash 代理，`_probe_time.py`）：

```
testnet  /fapi/v1/time → offset +1139ms（RTT 2257ms）
live     /fapi/v1/time → offset  +819ms（RTT 1644ms）
testnet  exchangeInfo.serverTime 比 /fapi/v1/time 早 231,365s（≈ 2.68 天，边缘缓存陈旧）
live     exchangeInfo.serverTime 比 /fapi/v1/time 早  28,642s（≈ 7.96 小时，同样陈旧）
```

⇒ ① **时间基准只认 `/fapi/v1/time`**（`exchangeInfo.serverTime` 是缓存值，会把你带偏几小时）；
② **recvWindow 缺省取 10000ms**（RTT 实测 1.6~2.3s，5s 在代理抖动时会撞 `-1021`），上限硬 60000。

## 3. 幂等：`newClientOrderId` 是**唯一**防线，且必须由调用方给

- 官方：`newClientOrderId`「A unique id among open orders. Automatically generated if not sent.」
  规则 `^[\.A-Z\:/a-z0-9_-]{1,36}$`。⚠️ 注意"**among open orders**" —— 该 id 只在**未结束**订单范围内唯一，
  订单成交/撤单后同名 id **可以再次被接收** ⇒ 它**不是**永久幂等键，只是"同一笔意图"的关联键。
- 因此本模块的纪律：
  1. `new_client_order_id` **必填、不自动生成**（自动生成 = 放弃幂等）；
  2. `POST /fapi/v1/order` **永不**因网络异常自动重发 —— 先 `GET /fapi/v1/order?origClientOrderId=…`
     问交易所"这一单在不在"：在 ⇒ 直接把交易所那单返回（`dedupe="query_after_ambiguous"`）；
     明确 `-2013`(NO_SUCH_ORDER) ⇒ 才允许重发一次，且**沿用同一个 cid**；
  3. 服务端回 `-4116 DUPLICATED_CLIENT_ORDER_ID` ⇒ 视为**幂等命中**（不是错误）：回查后返回已有单；
  4. 故障语义按官方 HTTP 章节：`503 + "Unknown error, please check your request or try again later."`
     ⇒ **执行状态 UNKNOWN（可能已成功）**，官方原文要求"先查询再重试，避免重复单"
     <https://developers.binance.com/docs/derivatives/usds-margined-futures/general-info>。
- 全流程证据留在 `PlaceResult`（`post_attempts` / `dedupe` / `recovered_via`）里，调用方可断言。

## 4. 限频：两套额度，别只盯 weight

| 额度 | 口径 | 响应头 | 实测上限（2026-10-23） |
|:--|:--|:--|:--|
| IP weight | **按 IP**，与其他进程/他人共享 | `X-MBX-USED-WEIGHT-1M` | live **2400/min**；**testnet 6000/min** |
| 订单数 | **按账户**（同一 API key 共享） | `X-MBX-ORDER-COUNT-10S` / `-1M` | 300/10s、1200/min（两环境相同） |

关键细节（官方原文）：`POST /fapi/v1/order` 的 **IP weight = 0**，只计入订单数限制；
`GET /fapi/v1/openOrders` **带 symbol 是 1、不带是 40**；`positionRisk`/`account`/`balance`/`userTrades` 各 5。
本模块把这三件事都记账：weight 走令牌桶、订单数走本地计数 + 响应头校准、超 90% 预警、到顶 fail-closed。

## 5. 错误码：已知分类 + **未知码 fail-closed**

`ERROR_NAMES` 是官方「Error Codes」页 207 个码的**全量抄本**（抽取脚本 `_gen_codes.py`，
源 <https://developers.binance.com/docs/derivatives/usds-margined-futures/error-code>）。
分类（`classify()`）按码段 + 显式覆盖：

- `auth`（-2014/-2015/-1022/-1002/-4056/-4057）：凭据/签名问题 ⇒ 不可重试、告警
- `time`（-1021）：时间偏差 ⇒ 分类为 `time`、**不可重试**；🔴 **本模块不会自动重同步**
  （2026-12-02 明确：刻意不做 —— 自动纠正会把"本机时钟偏了"这个根因掩盖成偶发噪声）。
  **调用方负责**在每轮开头 `sync_time()`（`tick.py` / `magic.py::_ensure_time_sync` 都这么做）；
  本类只保证签名时间 = 本地墙钟 + `time_sync.offset_ms`
- `rate`（-1003/-1015/-1008）：限频 ⇒ 走封禁退避
- `duplicate`（-4116）：幂等命中（特殊：`place_order` 内会转成成功）
- `no_such_order`（-2013）：对账信号（不是故障）
- `order_rejected`（-2010/-2011/-2019/-2020/-2021/-2022/-4131/-4164/-4001..-4017）：业务拒绝，不可重试
- `param`（-1100..-1199 及 -1023/-1111 等）：我们发错了，不可重试
- `protocol`（-1000/-1001/-1006/-1007/-1008）：协议层，只有幂等请求可重试
- **未收录码 ⇒ `UmUnknownCode`（fail-closed）**：绝不当作成功、绝不降级为"忽略"，也不重试。

## 6. 安全：凭据只在环境变量里

`BINANCE_API_KEY` / `BINANCE_API_SECRET`（**只**从环境读；不读文件、不读命令行参数）。
本模块对凭据做三件事：`__repr__` 打码、异常消息 `redact()`、`--json` 输出递归打码。
`selftest.py` 有一条专门的"凭据不得出现在任何输出里"的回归。

## 7. 端点覆盖（本模块实现了什么）

| 用途 | 方法 | 路径 | weight | 备注 |
|:--|:--|:--|--:|:--|
| 服务器时间 | GET | `/fapi/v1/time` | 1 | 时间基准唯一来源 |
| 合约元数据 | GET | `/fapi/v1/exchangeInfo` | 1 | 取 filters / rateLimits |
| 账户权益 | GET | `/fapi/v2/account` | 5 | `totalWalletBalance`/`totalMarginBalance`/`positions` |
| 分币种余额 | GET | `/fapi/v2/balance` | 5 | `balance`/`availableBalance` |
| 持仓 | GET | `/fapi/v2/positionRisk` | 5 | `positionAmt`/`entryPrice`/`unRealizedProfit` |
| 当前挂单 | GET | `/fapi/v1/openOrders` | 1（无 symbol 40） | 对账"多单/缺单" |
| 单笔查询 | GET | `/fapi/v1/order` | 1 | **幂等回查的唯一手段** |
| 下单 | POST | `/fapi/v1/order` | 0 IP / 1 订单数 | 必须带调用方给的 cid |
| 下单预检 | POST | `/fapi/v1/order/test` | 未查证（按 0 记） | 只校验不下单 |
| 撤单 | DELETE | `/fapi/v1/order` | 1 | `orderId` 或 `origClientOrderId` 二选一 |
| 成交明细 | GET | `/fapi/v1/userTrades` | 5 | 单次窗口 **≤7 天**、只可查近 3 个月、limit ≤1000 |
| 杠杆 | POST | `/fapi/v1/leverage` | 1 | 上限见 `leverageBracket[0].initialLeverage` |

（weight 与参数口径全部取自同日抓取的官方文档正文，落盘在 `_docs\` 下，链接见 `查证台账.md`。）

## 8. 已知未覆盖（留给执行层，别以为这里有）

- WebSocket `userDataStream`（成交/持仓实时推送）：本原型只做 REST 轮询。**上真金前必须补**：
  REST 轮询 `positionRisk` 的延迟与限频都不适合做风控触发。
- `batchOrders`（批量下单）、algo 单（`/fapi/v1/algoOrder`）、`countdownCancelAll`（断线自杀单）。
- 多资产模式 / 组合保证金、`marginType` 切换、`positionSide=HEDGE` 双向持仓的完整会计。
- `orderId` ↔ `clientOrderId` 的**全局**历史映射（`GET /fapi/v1/allOrders` 只保留近 7 天）。
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence
from urllib.parse import quote, urlencode

# ── 项目根：`ADATA_ROOT` 优先，否则按本文件位置推导（`<根>\apps\live_crypto\binance_um.py` → 上两级）
#    🔴 2026-10-23 转正时改：原为字面量 `E:\A-data` —— 容器里（`/opt/adata`）会指向不存在的目录，
#    `from _cryptosrc import ...` 直接 ModuleNotFoundError。推导口径与 `apps/live/config.py` 一致。
_ENV_ROOT = os.environ.get("ADATA_ROOT")
ROOT = Path(_ENV_ROOT).resolve() if _ENV_ROOT else Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "v2"))

from _cryptosrc import (CryptoBudgetError, CryptoSourceError,  # noqa: E402
                        HttpClient, ban_remaining_s)

try:                                            # 仅用于 GBK 控制台下不炸（项目铁律 14）
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:                               # pragma: no cover
    pass

# ---------------------------------------------------------------- 常量

#: 双环境（2026-10-23 实测均可达；testnet 与 live 的**数量精度不同**，见 `_probe_docs2.py`）
ENVS: dict[str, str] = {
    "testnet": "https://testnet.binancefuture.com",
    "live": "https://fapi.binance.com",
}

#: 凭据环境变量（唯一来源；不许落文件、不许进命令行）
ENV_KEY = "BINANCE_API_KEY"
ENV_SECRET = "BINANCE_API_SECRET"

#: 交易开关（双钥匙：显式参数 + 环境变量；缺省关闭 ⇒ fail-closed）
ENV_ALLOW_TRADE = "ADATA_UM_ALLOW_TRADE"

#: `recvWindow`：缺省 10000（实测 RTT 1.6~2.3s），硬上限 60000（官方 max）
RECV_WINDOW_DEFAULT_MS = 10_000
RECV_WINDOW_MAX_MS = 60_000
RECV_WINDOW_MIN_MS = 1_000

#: 官方 `newClientOrderId` 规则：`^[\.A-Z\:/a-z0-9_-]{1,36}$`
CID_RE = re.compile(r"^[\.A-Za-z0-9_:\-/]{1,36}$")

#: 官方 HTTP 语义里"执行状态未知"的原文（503）——见到即按 ambiguous 处理
UNKNOWN_OUTCOME_MARK = "unknown error, please check your request"

#: 官方错误码 → 名称（全量 207 条，抽取自 Error Codes 页；见模块头 §5）
ERROR_NAMES: dict[int, str] = {
    -1000: 'UNKNOWN',
    -1001: 'DISCONNECTED',
    -1002: 'UNAUTHORIZED',
    -1003: 'TOO_MANY_REQUESTS',
    -1004: 'DUPLICATE_IP',
    -1005: 'NO_SUCH_IP',
    -1006: 'UNEXPECTED_RESP',
    -1007: 'TIMEOUT',
    -1008: 'R',
    -1010: 'ERROR_MSG_RECEIVED',
    -1011: 'NON_WHITE_LIST',
    -1013: 'INVALID_MESSAGE',
    -1014: 'UNKNOWN_ORDER_COMPOSITION',
    -1015: 'TOO_MANY_ORDERS',
    -1016: 'SERVICE_SHUTTING_DOWN',
    -1020: 'UNSUPPORTED_OPERATION',
    -1021: 'INVALID_TIMESTAMP',
    -1022: 'INVALID_SIGNATURE',
    -1023: 'START_TIME_GREATER_THAN_END_TIME',
    -1099: 'NOT_FOUND',
    -1100: 'ILLEGAL_CHARS',
    -1101: 'TOO_MANY_PARAMETERS',
    -1102: 'MANDATORY_PARAM_EMPTY_OR_MALFORMED',
    -1103: 'UNKNOWN_PARAM',
    -1104: 'UNREAD_PARAMETERS',
    -1105: 'PARAM_EMPTY',
    -1106: 'PARAM_NOT_REQUIRED',
    -1108: 'BAD_ASSET',
    -1109: 'BAD_ACCOUNT',
    -1110: 'BAD_INSTRUMENT_TYPE',
    -1111: 'BAD_PRECISION',
    -1112: 'NO_DEPTH',
    -1113: 'WITHDRAW_NOT_NEGATIVE',
    -1114: 'TIF_NOT_REQUIRED',
    -1115: 'INVALID_TIF',
    -1116: 'INVALID_ORDER_TYPE',
    -1117: 'INVALID_SIDE',
    -1118: 'EMPTY_NEW_CL_ORD_ID',
    -1119: 'EMPTY_ORG_CL_ORD_ID',
    -1120: 'BAD_INTERVAL',
    -1121: 'BAD_SYMBOL',
    -1122: 'INVALID_SYMBOL_STATUS',
    -1125: 'INVALID_LISTEN_KEY',
    -1126: 'ASSET_NOT_SUPPORTED',
    -1127: 'MORE_THAN_XX_HOURS',
    -1128: 'OPTIONAL_PARAMS_BAD_COMBO',
    -1130: 'INVALID_PARAMETER',
    -1136: 'INVALID_NEW_ORDER_RESP_TYPE',
    -2010: 'NEW_ORDER_REJECTED',
    -2011: 'CANCEL_REJECTED',
    -2012: 'CANCEL_ALL_FAIL',
    -2013: 'NO_SUCH_ORDER',
    -2014: 'BAD_API_KEY_FMT',
    -2015: 'REJECTED_MBX_KEY',
    -2016: 'NO_TRADING_WINDOW',
    -2017: 'API_KEYS_LOCKED',
    -2018: 'BALANCE_NOT_SUFFICIENT',
    -2019: 'MARGIN_NOT_SUFFICIEN',
    -2020: 'UNABLE_TO_FILL',
    -2021: 'ORDER_WOULD_IMMEDIATELY_TRIGGER',
    -2022: 'REDUCE_ONLY_REJECT',
    -2023: 'USER_IN_LIQUIDATION',
    -2024: 'POSITION_NOT_SUFFICIENT',
    -2025: 'MAX_OPEN_ORDER_EXCEEDED',
    -2026: 'REDUCE_ONLY_ORDER_TYPE_NOT_SUPPORTED',
    -2027: 'MAX_LEVERAGE_RATIO',
    -2028: 'MIN_LEVERAGE_RATIO',
    -4000: 'INVALID_ORDER_STATUS',
    -4001: 'PRICE_LESS_THAN_ZERO',
    -4002: 'PRICE_GREATER_THAN_MAX_PRICE',
    -4003: 'QTY_LESS_THAN_ZERO',
    -4004: 'QTY_LESS_THAN_MIN_QTY',
    -4005: 'QTY_GREATER_THAN_MAX_QTY',
    -4006: 'STOP_PRICE_LESS_THAN_ZERO',
    -4007: 'STOP_PRICE_GREATER_THAN_MAX_PRICE',
    -4008: 'TICK_SIZE_LESS_THAN_ZERO',
    -4009: 'MAX_PRICE_LESS_THAN_MIN_PRICE',
    -4010: 'MAX_QTY_LESS_THAN_MIN_QTY',
    -4011: 'STEP_SIZE_LESS_THAN_ZERO',
    -4012: 'MAX_NUM_ORDERS_LESS_THAN_ZERO',
    -4013: 'PRICE_LESS_THAN_MIN_PRICE',
    -4014: 'PRICE_NOT_INCREASED_BY_TICK_SIZE',
    -4015: 'INVALID_CL_ORD_ID_LEN',
    -4016: 'PRICE_HIGHTER_THAN_MULTIPLIER_UP',
    -4017: 'MULTIPLIER_UP_LESS_THAN_ZERO',
    -4018: 'MULTIPLIER_DOWN_LESS_THAN_ZERO',
    -4019: 'COMPOSITE_SCALE_OVERFLOW',
    -4020: 'TARGET_STRATEGY_INVALID',
    -4021: 'INVALID_DEPTH_LIMIT',
    -4022: 'WRONG_MARKET_STATUS',
    -4023: 'QTY_NOT_INCREASED_BY_STEP_SIZE',
    -4024: 'PRICE_LOWER_THAN_MULTIPLIER_DOWN',
    -4025: 'MULTIPLIER_DECIMAL_LESS_THAN_ZERO',
    -4026: 'COMMISSION_INVALID',
    -4027: 'INVALID_ACCOUNT_TYPE',
    -4028: 'INVALID_LEVERAGE',
    -4029: 'INVALID_TICK_SIZE_PRECISION',
    -4030: 'INVALID_STEP_SIZE_PRECISION',
    -4031: 'INVALID_WORKING_TYPE',
    -4032: 'EXCEED_MAX_CANCEL_ORDER_SIZE',
    -4033: 'INSURANCE_ACCOUNT_NOT_FOUND',
    -4044: 'INVALID_BALANCE_TYPE',
    -4045: 'MAX_STOP_ORDER_EXCEEDED',
    -4046: 'NO_NEED_TO_CHANGE_MARGIN_TYPE',
    -4047: 'THERE_EXISTS_OPEN_ORDERS',
    -4048: 'THERE_EXISTS_QUANTITY',
    -4049: 'ADD_ISOLATED_MARGIN_REJECT',
    -4050: 'CROSS_BALANCE_INSUFFICIENT',
    -4051: 'ISOLATED_BALANCE_INSUFFICIENT',
    -4052: 'NO_NEED_TO_CHANGE_AUTO_ADD_MARGIN',
    -4053: 'AUTO_ADD_CROSSED_MARGIN_REJECT',
    -4054: 'ADD_ISOLATED_MARGIN_NO_POSITION_REJECT',
    -4055: 'AMOUNT_MUST_BE_POSITIVE',
    -4056: 'INVALID_API_KEY_TYPE',
    -4057: 'INVALID_RSA_PUBLIC_KEY',
    -4058: 'MAX_PRICE_TOO_LARGE',
    -4059: 'NO_NEED_TO_CHANGE_POSITION_SIDE',
    -4060: 'INVALID_POSITION_SIDE',
    -4061: 'POSITION_SIDE_NOT_MATCH',
    -4062: 'REDUCE_ONLY_CONFLICT',
    -4063: 'INVALID_OPTIONS_REQUEST_TYPE',
    -4064: 'INVALID_OPTIONS_TIME_FRAME',
    -4065: 'INVALID_OPTIONS_AMOUNT',
    -4066: 'INVALID_OPTIONS_EVENT_TYPE',
    -4067: 'POSITION_SIDE_CHANGE_EXISTS_OPEN_ORDERS',
    -4068: 'POSITION_SIDE_CHANGE_EXISTS_QUANTITY',
    -4069: 'INVALID_OPTIONS_PREMIUM_FEE',
    -4070: 'INVALID_CL_OPTIONS_ID_LEN',
    -4071: 'INVALID_OPTIONS_DIRECTION',
    -4072: 'OPTIONS_PREMIUM_NOT_UPDATE',
    -4073: 'OPTIONS_PREMIUM_INPUT_LESS_THAN_ZERO',
    -4074: 'OPTIONS_AMOUNT_BIGGER_THAN_UPPER',
    -4075: 'OPTIONS_PREMIUM_OUTPUT_ZERO',
    -4076: 'OPTIONS_PREMIUM_TOO_DIFF',
    -4077: 'OPTIONS_PREMIUM_REACH_LIMIT',
    -4078: 'OPTIONS_COMMON_ERROR',
    -4079: 'INVALID_OPTIONS_ID',
    -4080: 'OPTIONS_USER_NOT_FOUND',
    -4081: 'OPTIONS_NOT_FOUND',
    -4082: 'INVALID_BATCH_PLACE_ORDER_SIZE',
    -4083: 'PLACE_BATCH_ORDERS_FAIL',
    -4084: 'UPCOMING_METHOD',
    -4085: 'INVALID_NOTIONAL_LIMIT_COEF',
    -4086: 'INVALID_PRICE_SPREAD_THRESHOLD',
    -4087: 'REDUCE_ONLY_ORDER_PERMISSION',
    -4088: 'NO_PLACE_ORDER_PERMISSION',
    -4104: 'INVALID_CONTRACT_TYPE',
    -4105: 'SYMBOL_REDUCE_ONLY',
    -4106: 'SYMBOL_REDUCE_ONLY_BUY',
    -4107: 'SYMBOL_REDUCE_ONLY_SELL',
    -4109: 'INACTIVE_ACCOUNT',
    -4114: 'INVALID_CLIENT_TRAN_ID_LEN',
    -4115: 'DUPLICATED_CLIENT_TRAN_ID',
    -4116: 'DUPLICATED_CLIENT_ORDER_ID',
    -4117: 'STOP_ORDER_TRIGGERING',
    -4118: 'REDUCE_ONLY_MARGIN_CHECK_FAILED',
    -4120: 'STOP_ORDER_SWITCH_ALGO',
    -4131: 'MARKET_ORDER_REJECT',
    -4135: 'INVALID_ACTIVATION_PRICE',
    -4137: 'QUANTITY_EXISTS_WITH_CLOSE_POSITION',
    -4138: 'REDUCE_ONLY_MUST_BE_TRUE',
    -4139: 'ORDER_TYPE_CANNOT_BE_MKT',
    -4140: 'INVALID_OPENING_POSITION_STATUS',
    -4141: 'SYMBOL_ALREADY_CLOSED',
    -4142: 'STRATEGY_INVALID_TRIGGER_PRICE',
    -4144: 'INVALID_PAIR',
    -4161: 'ISOLATED_LEVERAGE_REJECT_WITH_POSITION',
    -4164: 'MIN_NOTIONAL',
    -4165: 'INVALID_TIME_INTERVAL',
    -4167: 'ISOLATED_REJECT_WITH_JOINT_MARGIN',
    -4168: 'JOINT_MARGIN_REJECT_WITH_ISOLATED',
    -4169: 'JOINT_MARGIN_REJECT_WITH_MB',
    -4170: 'JOINT_MARGIN_REJECT_WITH_OPEN_ORDER',
    -4171: 'NO_NEED_TO_CHANGE_JOINT_MARGIN',
    -4172: 'JOINT_MARGIN_REJECT_WITH_NEGATIVE_BALANCE',
    -4183: 'ISOLATED_REJECT_WITH_JOINT_MARGIN',
    -4184: 'PRICE_LOWER_THAN_STOP_MULTIPLIER_DOWN',
    -4189: 'ACCOUNT_REDUCE_ONLY',
    -4192: 'COOLING_OFF_PERIOD',
    -4202: 'ADJUST_LEVERAGE_KYC_FAILED',
    -4203: 'ADJUST_LEVERAGE_ONE_MONTH_FAILED',
    -4205: 'ADJUST_LEVERAGE_X_DAYS_FAILED',
    -4206: 'ADJUST_LEVERAGE_KYC_LIMIT',
    -4208: 'ADJUST_LEVERAGE_ACCOUNT_SYMBOL_FAILED',
    -4209: 'ADJUST_LEVERAGE_SYMBOL_FAILED',
    -4210: 'STOP_PRICE_HIGHER_THAN_PRICE_MULTIPLIER_LIMIT',
    -4211: 'STOP_PRICE_LOWER_THAN_PRICE_MULTIPLIER_LIMIT',
    -4400: 'TRADING_QUANTITATIVE_RULE',
    -4401: 'LARGE_POSITION_SYM_RULE',
    -4402: 'COMPLIANCE_BLACK_SYMBOL_RESTRICTION',
    -4403: 'ADJUST_LEVERAGE_COMPLIANCE_FAILED',
    -4425: 'JOINT_MARGIN_REJECT_WITH_SIGNAL_LEAD',
    -5021: 'FOK_ORDER_REJECT',
    -5022: 'GTX_ORDER_REJECT',
    -5024: 'MOVE_ORDER_NOT_ALLOWED_SYMBOL_REASON',
    -5025: 'LIMIT_ORDER_ONLY',
    -5026: 'E',
    -5027: 'SAME_ORDER',
    -5028: 'ME_RECVWINDOW_REJECT',
    -5029: 'MODIFICATION_MIN_NOTIONAL',
    -5037: 'INVALID_PRICE_MATCH',
    -5038: 'UNSUPPORTED_ORDER_TYPE_PRICE_MATCH',
    -5039: 'INVALID_SELF_TRADE_PREVENTION_MODE',
    -5040: 'FUTURE_GOOD_TILL_DATE',
    -5041: 'BBO_ORDER_REJECT',
    -5043: 'E',
    -5047: 'NOT_REDUCE_ONLY_ORDER',
}

#: 订单数限制缺省值（两环境 exchangeInfo 实测一致；可用 `load_exchange_info()` 刷新）
ORDER_LIMIT_10S = 300
ORDER_LIMIT_1M = 1200

#: 端点 weight（官方文档 2026-10-23 抄录；`None` = 依赖参数，走 `weight_of()` 判断）
WEIGHTS: dict[tuple[str, str], int | None] = {
    ("GET", "/fapi/v1/time"): 1,
    ("GET", "/fapi/v1/exchangeInfo"): 1,
    ("GET", "/fapi/v2/account"): 5,
    ("GET", "/fapi/v2/balance"): 5,
    ("GET", "/fapi/v2/positionRisk"): 5,
    ("GET", "/fapi/v1/openOrders"): None,      # 带 symbol=1 / 不带=40
    ("GET", "/fapi/v1/allOrders"): 5,
    ("GET", "/fapi/v1/order"): 1,
    ("GET", "/fapi/v1/userTrades"): 5,
    # 🔴 2026-11-04：官方 "share **500/5min/IP** rate limit with /fapi/v1/fundingInfo"
    #    ⇒ 它不走 weight 口径，这里按 IP weight 1 记账（真实约束是那条 500/5min 请求数限制；
    #    本方法调用量每日 ≤ 数百次，远低于它）。正文落盘
    #    `工作区\funding3d实盘_20261104\_docs_fundingrate.txt`。
    ("GET", "/fapi/v1/fundingRate"): 1,
    ("POST", "/fapi/v1/order"): 0,             # IP weight 0；计入订单数限制
    ("POST", "/fapi/v1/order/test"): 0,        # 官方该页未显式列 weight，按 0 保守记（响应头会校准）
    ("DELETE", "/fapi/v1/order"): 1,
    ("POST", "/fapi/v1/leverage"): 1,
    ("POST", "/fapi/v1/marginType"): 1,
}

#: userTrades 单次请求允许的最大时间窗（官方："cannot be longer than 7 days"）
USER_TRADES_MAX_WINDOW_MS = 7 * 86_400_000

#: userTrades 可回溯上限（官方："Only support querying trade in the past 3 months"）
USER_TRADES_MAX_LOOKBACK_MS = 90 * 86_400_000

#: 重试/封禁次数的硬上限（与基类一致：封禁不消耗重试次数，但要防死循环）
BAN_MAX_WAITS = 3


# ---------------------------------------------------------------- 错误模型

class UmError(Exception):
    """所有本模块异常的基类。**消息里永不出现凭据**（由 `redact()` 兜底）。"""

    category = "unknown"
    retryable = False

    def __init__(self, msg: str, *, code: int | None = None, http_status: int | None = None,
                 detail: str = ""):
        self.msg = msg
        self.code = code
        self.http_status = http_status
        self.detail = detail
        super().__init__(msg)

    def to_dict(self) -> dict:
        return {"error": type(self).__name__, "category": self.category, "code": self.code,
                "http_status": self.http_status, "retryable": self.retryable, "msg": self.msg}


class UmConfigError(UmError):
    """配置/参数用法错误（缺凭据、recvWindow 越界、cid 非法…）—— **不重试**。"""
    category = "config"


class UmTransportError(UmError):
    """网络层失败（连接/超时）。对**非幂等**请求 ⇒ 执行状态未知，用 `UmUnknownOutcome` 表达。"""
    category = "transport"
    retryable = True


class UmUnknownOutcome(UmError):
    """**执行状态未知**（网络中断在发送之后 / 503 unknown error）。

    官方原文要求先查询再决定是否重发，避免重复单 —— 调用方必须用
    `place_order()`（它内置回查）或自己按 `client_order_id` 回查。
    """
    category = "unknown_outcome"


class UmApiError(UmError):
    """交易所返回了结构化错误码（`{"code":…,"msg":…}`）。"""


class UmRateLimitError(UmApiError):
    category = "rate"
    retryable = True


class UmTimeSkewError(UmApiError):
    category = "time"
    retryable = False


class UmAuthError(UmApiError):
    category = "auth"
    retryable = False


class UmRejectedError(UmApiError):
    category = "order_rejected"
    retryable = False


class UmNoSuchOrder(UmApiError):
    category = "no_such_order"
    retryable = False


class UmDuplicateClientOrderId(UmApiError):
    category = "duplicate"
    retryable = False


class UmProtocolError(UmError):
    """响应不是预期的 JSON / 结构（含 WAF 返回 HTML 页）—— fail-closed。"""
    category = "protocol"


class UmUnknownCode(UmApiError):
    """**未收录的错误码**（官方 207 条之外）—— fail-closed：不当成功、不降级、不重试。"""
    category = "unknown_code"
    retryable = False


#: 显式分类覆盖（码 → (类别, 是否可重试)）；不在表里的按码段归类的规则见 `classify()`
_OVERRIDES: dict[int, tuple[str, bool]] = {
    -1000: ("protocol", True),      # UNKNOWN
    -1001: ("protocol", True),      # DISCONNECTED
    -1006: ("protocol", True),      # UNEXPECTED_RESP
    -1007: ("protocol", True),      # TIMEOUT
    -1008: ("rate", True),          # 系统级限流（官方：减仓/只减仓豁免）
    -1002: ("auth", False),         # UNAUTHORIZED
    -1003: ("rate", True),          # TOO_MANY_REQUESTS / IP banned
    -1015: ("rate", True),          # TOO_MANY_ORDERS
    -1021: ("time", False),         # INVALID_TIMESTAMP
    -1022: ("auth", False),         # INVALID_SIGNATURE
    -2013: ("no_such_order", False),  # NO_SUCH_ORDER
    -2014: ("auth", False),         # BAD_API_KEY_FMT
    -2015: ("auth", False),         # REJECTED_MBX_KEY
    -4116: ("duplicate", False),    # DUPLICATED_CLIENT_ORDER_ID
    -4056: ("auth", False),         # INVALID_API_KEY_TYPE
    -4057: ("auth", False),         # INVALID_RSA_PUBLIC_KEY
}

#: 分派到具体异常类
_EXC_BY_CATEGORY: dict[str, type[UmApiError]] = {
    "rate": UmRateLimitError,
    "time": UmTimeSkewError,
    "auth": UmAuthError,
    "order_rejected": UmRejectedError,
    "no_such_order": UmNoSuchOrder,
    "duplicate": UmDuplicateClientOrderId,
}


def classify(code: int | None) -> tuple[str, bool]:
    """错误码 → `(类别, 是否可重试)`。

    **未收录的码一律 `("unknown_code", False)`** —— fail-closed 的唯一入口。
    """
    if code is None:
        return ("unknown_code", False)
    if code in _OVERRIDES:
        return _OVERRIDES[code]
    if code not in ERROR_NAMES:
        return ("unknown_code", False)
    if -1099 <= code <= -1000:
        return ("protocol", False)
    if -1199 <= code <= -1100:
        return ("param", False)
    if -2099 <= code <= -2000:
        return ("order_rejected", False)
    if -4199 <= code <= -4000:
        return ("order_rejected", False)
    return ("unknown_code", False)


def make_api_error(code: int | None, msg: str, *, http_status: int | None = None,
                   ctx: str = "") -> UmApiError:
    """把 `(code, msg)` 变成**具体类型**的异常；未知码 ⇒ `UmUnknownCode`（fail-closed）。"""
    category, retryable = classify(code)
    name = ERROR_NAMES.get(code, "UNRECOGNIZED")
    text = f"{ctx + ': ' if ctx else ''}[{code} {name}] {msg}".strip()
    if category == "unknown_code":
        return UmUnknownCode(
            f"{text} —— 未收录的错误码，按 fail-closed 拒绝（既不当成功，也不重试）",
            code=code, http_status=http_status)
    cls = _EXC_BY_CATEGORY.get(category, UmApiError)
    err = cls(text, code=code, http_status=http_status)
    err.retryable = retryable
    err.category = category
    return err


# ---------------------------------------------------------------- 签名

def sign_payload(secret: str, payload: str) -> str:
    """HMAC-SHA256(secret, payload) → 小写 hex（官方：签名不区分大小写）。

    ⚠️ `payload` 必须是**将要原样发送**的那个字符串 —— 本模块 `_request()` 就是这么做的，
    不做任何"发出去再重新编码"的动作（否则签名与实际请求体不一致 ⇒ `-1022`）。
    """
    if not secret:
        raise UmConfigError("secret 为空，拒绝签名")
    try:
        msg = payload.encode("ascii")          # 官方参数只允许 ASCII；非 ASCII 一律拒（fail-closed）
    except UnicodeEncodeError as e:
        raise UmConfigError(
            f"签名载荷含非 ASCII 字符（Binance 参数只允许 ASCII）：{e}") from None
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def fmt_value(v: Any) -> str:
    """把参数值序列化成**签名用**的字符串。

    - `bool` → `"true"/"false"`（官方枚举用小写字符串）
    - `Decimal` → 定点表示（**绝不**科学计数法；价格/数量必须走这里）
    - `int` → 十进制
    - `float` → **拒绝**（二进制浮点会在第 15 位引入误差 ⇒ 精度类拒单 `-1111`）
    """
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, Decimal):
        return format(v, "f")
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        raise UmConfigError(
            f"参数 {v!r} 是 float：价格/数量请用 Decimal 或 str（避免二进制浮点误差）")
    return str(v)


def encode_payload(pairs: Sequence[tuple[str, Any]]) -> str:
    """`[(k, v), …]` → `k1=v1&k2=v2`（percent-encode，签名与发送共用**同一个**串）。"""
    return urlencode([(k, fmt_value(v)) for k, v in pairs], quote_via=quote, safe="")


def valid_client_order_id(cid: str) -> bool:
    """官方规则 `^[\\.A-Z\\:/a-z0-9_-]{1,36}$`（长度 1~36）。"""
    return bool(cid) and bool(CID_RE.match(cid))


# ---------------------------------------------------------------- 过滤器

def filter_map(symbol_info: Mapping[str, Any]) -> dict[str, dict]:
    """`exchangeInfo.symbols[i].filters` → `{filterType: {...}}`。"""
    return {f.get("filterType"): f for f in (symbol_info.get("filters") or [])}


def check_order_filters(symbol_info: Mapping[str, Any], *, price: Decimal | None = None,
                        qty: Decimal | None = None, notional: Decimal | None = None,
                        reduce_only: bool = False, is_market: bool = False) -> list[str]:
    """下单前**离线**校验 PRICE_FILTER / LOT_SIZE / MIN_NOTIONAL；返回问题清单（空 = 通过）。

    这是纯函数（不联网），`selftest.py` 用它证明"精度/最小名义价值这类拒单能被本地先挡掉"。
    ⚠️ 只校验本模块用到的三种过滤器；`PERCENT_PRICE`（-4131）与 `POSITION_RISK_CONTROL`
    依赖盘口/账户状态，**只能**由交易所判。
    """
    f = filter_map(symbol_info)
    problems: list[str] = []
    L = f.get("LOT_SIZE") or {}
    P = f.get("PRICE_FILTER") or {}
    M = (f.get("MARKET_LOT_SIZE") or {}) if is_market else {}
    if qty is not None:
        step = Decimal(L.get("stepSize") or "0")
        min_q = Decimal(L.get("minQty") or "0")
        max_q = Decimal(L.get("maxQty") or "0")
        if qty <= 0:
            problems.append(f"qty={qty} ≤ 0")
        if step > 0 and (qty / step) != (qty / step).to_integral_value():
            problems.append(f"qty={qty} 不是 stepSize={step} 的整数倍")
        if min_q and qty < min_q:
            problems.append(f"qty={qty} < minQty={min_q}")
        if max_q and qty > max_q:
            problems.append(f"qty={qty} > maxQty={max_q}")
        # 🔴 DEF-20261115-03：**市价单还要过 `MARKET_LOT_SIZE`**（交易所对市价单按它卡 maxQty）。
        #    旧实现只看 LOT_SIZE ⇒ 1000BONKUSDT 293,493 张本地"合法"、交易所 -4005 拒。
        if M:
            m_max = Decimal(M.get("maxQty") or "0")
            m_min = Decimal(M.get("minQty") or "0")
            m_step = Decimal(M.get("stepSize") or "0")
            if m_max and qty > m_max:
                problems.append(f"qty={qty} > MARKET_LOT_SIZE.maxQty={m_max}（市价单会被 -4005 拒）")
            if m_min and qty < m_min:
                problems.append(f"qty={qty} < MARKET_LOT_SIZE.minQty={m_min}")
            if m_step > 0 and (qty / m_step) != (qty / m_step).to_integral_value():
                problems.append(f"qty={qty} 不是 MARKET_LOT_SIZE.stepSize={m_step} 的整数倍")
    if price is not None:
        tick = Decimal(P.get("tickSize") or "0")
        if price <= 0:
            problems.append(f"price={price} ≤ 0")
        if tick > 0 and (price / tick) != (price / tick).to_integral_value():
            problems.append(f"price={price} 不是 tickSize={tick} 的整数倍")
    mn = f.get("MIN_NOTIONAL") or {}
    if notional is not None and mn and not reduce_only:
        floor = Decimal(mn.get("notional") or "0")
        if floor and notional < floor:
            problems.append(f"notional={notional} < MIN_NOTIONAL={floor}（reduceOnly 才豁免）")
    return problems


# ---------------------------------------------------------------- 时间同步

@dataclass
class TimeSync:
    offset_ms: int = 0
    rtt_ms: int = 0
    measured_at_ms: int = 0
    samples: int = 0
    source: str = "/fapi/v1/time"

    def to_dict(self) -> dict:
        return {"offset_ms": self.offset_ms, "rtt_ms": self.rtt_ms,
                "measured_at_ms": self.measured_at_ms, "samples": self.samples,
                "source": self.source}


@dataclass
class PlaceResult:
    """一次下单的**完整证据**（幂等是否生效、发了几次、靠什么收敛的）。"""
    order: dict
    client_order_id: str
    dedupe: str = "none"            # none | query_after_ambiguous | duplicate_cid | ledger_hit
    post_attempts: int = 0
    recovered_via: str = ""         # "" | "/fapi/v1/order?origClientOrderId=…"
    ambiguous_errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"order": self.order, "client_order_id": self.client_order_id,
                "dedupe": self.dedupe, "post_attempts": self.post_attempts,
                "recovered_via": self.recovered_via,
                "ambiguous_errors": list(self.ambiguous_errors)}


# ---------------------------------------------------------------- 客户端

class UmClient(HttpClient):
    """U 本位合约私有端点客户端（testnet / live 双环境）。

    继承 `_cryptosrc.HttpClient` ⇒ 代理、重试、预算、weight 令牌桶、封禁退避全部复用；
    本类只补：**签名发送**、**精确 weight 记账**、**订单数额度**、**幂等回查**。
    """

    def __init__(self, env: str = "testnet", *, api_key: str | None = None,
                 api_secret: str | None = None, recv_window_ms: int = RECV_WINDOW_DEFAULT_MS,
                 base_url: str | None = None, **http_kw: Any):
        if env not in ENVS and not base_url:
            raise UmConfigError(f"env 必须是 {sorted(ENVS)} 之一（收到 {env!r}）")
        self.env = env
        self.base_url = (base_url or ENVS.get(env, "")).rstrip("/")
        self._api_key = api_key if api_key is not None else os.environ.get(ENV_KEY, "")
        self._api_secret = api_secret if api_secret is not None else os.environ.get(ENV_SECRET, "")
        self.recv_window_ms = self._check_recv_window(recv_window_ms)
        super().__init__(**http_kw)
        self.time_sync = TimeSync()
        #: 是否检查**跨进程**限流封禁（`_state\加密\weight_ban.json`）。生产恒 True；
        #: 离线自测置 False —— 否则别人留下的封禁记录会让自测卡在 `_wait_ban()` 里。
        self.ban_guard = True
        #: 订单数额度（按账户；响应头校准）
        self.used_order_10s = 0
        self.used_order_1m = 0
        self.call_log: list[dict] = []          # 每次请求的 (method, path, weight, status)
        self.symbols: dict[str, dict] = {}      # exchangeInfo 缓存
        #: 🔴 探针模式（`DEF-20261111-21`）：由 `probe_guard.probe_client()` 置 True。
        #: **生产恒 False** ⇒ 下面的 `_refuse_if_probe_on_live()` 是空操作（零行为变化）。
        #: 置 True 后，任何下单/条件单在**发请求之前**都要过「不许打实盘账户」的硬校验。
        self.probe_mode = False
        self.probe_state_dir: str | None = None
        self.probe_purpose: str = ""

    # -- 凭据 / 打码 ---------------------------------------------------------------
    def _redact(self, text: str) -> str:
        """把 key/secret 的**完整出现**替换成 `***`（异常消息与日志出口都过它）。"""
        out = str(text)
        for s in (self._api_secret, self._api_key):
            if s and len(s) >= 6:
                out = out.replace(s, "***")
        return out

    @property
    def has_credentials(self) -> bool:
        return bool(self._api_key and self._api_secret)

    def _require_credentials(self) -> None:
        if not self._api_key:
            raise UmConfigError(f"缺少 API key：请设置环境变量 {ENV_KEY}（不许写进文件/命令行）")
        if not self._api_secret:
            raise UmConfigError(f"缺少 API secret：请设置环境变量 {ENV_SECRET}")

    def _refuse_if_probe_on_live(self) -> None:
        """探针客户端的**下单前硬校验**（`DEF-20261111-21`）。

        * 非探针客户端（生产）⇒ **立即返回，零行为变化**；
        * 探针客户端 ⇒ 交给 `probe_guard.require_sandbox_account()` 判：目标不是沙箱、
          或凭据与引擎凭据同指纹 ⇒ 抛 `ProbeRefused`（**在发请求之前**）并留痕。

        为什么放在这里（纵深防御）：`probe_guard.probe_client()` 是唯一入口，但入口之外
        仍可能有人直接 `UmClient(env="live")` 再手动置 `probe_mode=True` —— 这一层兜住。
        """
        if not getattr(self, "probe_mode", False):
            return
        from .probe_guard import require_sandbox_account           # noqa: PLC0415

        require_sandbox_account(env=self.env, api_key=self._api_key,
                                base_url=self.base_url,
                                purpose=str(getattr(self, "probe_purpose", "") or ""),
                                state_dir=getattr(self, "probe_state_dir", None))

    def __repr__(self) -> str:                  # 凭据永不出现在 repr 里
        return (f"UmClient(env={self.env!r}, key={'***' if self._api_key else None}, "
                f"recv_window_ms={self.recv_window_ms})")

    # -- recvWindow / 时间 ---------------------------------------------------------
    @staticmethod
    def _check_recv_window(ms: int) -> int:
        if not isinstance(ms, int) or isinstance(ms, bool):
            raise UmConfigError(f"recvWindow 必须是 int 毫秒（收到 {ms!r}）")
        if ms < RECV_WINDOW_MIN_MS or ms > RECV_WINDOW_MAX_MS:
            raise UmConfigError(
                f"recvWindow={ms} 越界：官方上限 {RECV_WINDOW_MAX_MS}ms，本模块下限 "
                f"{RECV_WINDOW_MIN_MS}ms（太小会被代理抖动打成 -1021）")
        return ms

    def now_ms(self) -> int:
        """**签名用**的当前时间 = 本地墙钟 + 与服务器的偏差（`sync_time()` 测出）。"""
        return int(time.time() * 1000) + self.time_sync.offset_ms

    def sync_time(self, samples: int = 3) -> TimeSync:
        """采样 `/fapi/v1/time` 求中位偏差（含 RTT 半程补偿）。

        为什么不用 `exchangeInfo.serverTime`：2026-10-23 实测它**陈旧**（testnet 早 2.68 天、
        live 早 7.96 小时，边缘缓存）—— 用它会直接把签名时间带偏成 `-1021`。
        """
        offsets: list[int] = []
        rtts: list[int] = []
        for _ in range(max(1, int(samples))):
            t0 = int(time.time() * 1000)
            data = self._request("GET", "/fapi/v1/time", signed=False, weight=1)
            t1 = int(time.time() * 1000)
            try:
                server = int(data["serverTime"])
            except (KeyError, TypeError, ValueError):
                raise UmProtocolError(f"/fapi/v1/time 返回缺 serverTime：{data!r}") from None
            offsets.append(server - (t0 + t1) // 2)
            rtts.append(t1 - t0)
        offsets.sort()
        rtts.sort()
        mid = offsets[len(offsets) // 2]
        self.time_sync = TimeSync(offset_ms=mid, rtt_ms=rtts[len(rtts) // 2],
                                  measured_at_ms=int(time.time() * 1000),
                                  samples=len(offsets))
        return self.time_sync

    # -- weight / 限频 -------------------------------------------------------------
    @staticmethod
    def weight_of(method: str, path: str, pairs: Sequence[tuple[str, Any]] = ()) -> int:
        """端点真实 weight（官方文档口径）。未知端点按 **1** 记并由响应头校准（宁可低估）。"""
        m = method.upper()
        if (m, path) not in WEIGHTS:
            return 1
        w = WEIGHTS[(m, path)]
        if w is not None:
            return w
        # openOrders：带 symbol=1 / 不带=40（官方："Careful when accessing this with no symbol."）
        if path == "/fapi/v1/openOrders":
            return 1 if any(k == "symbol" for k, _ in pairs) else 40
        return 1

    def _note_usage(self, headers: Mapping[str, str]) -> None:
        """响应头记账：weight（IP）+ 订单数（账户）。"""
        h = {str(k).lower(): v for k, v in (headers or {}).items()}
        used_w = h.get("x-mbx-used-weight-1m")
        if used_w:
            try:
                self._bucket.note_server_used(used_w)     # 基类：回填 weight 令牌桶
            except Exception:                             # pragma: no cover
                pass
        for key, attr in (("x-mbx-order-count-10s", "used_order_10s"),
                          ("x-mbx-order-count-1m", "used_order_1m")):
            v = h.get(key)
            if v:
                try:
                    setattr(self, attr, int(v))
                except (TypeError, ValueError):
                    pass

    def _check_order_budget(self, *, limit_10s: int = ORDER_LIMIT_10S,
                            limit_1m: int = ORDER_LIMIT_1M) -> None:
        """订单数到顶 ⇒ **fail-closed**（在下单前就拒，别去撞 `-1015`）。"""
        if self.used_order_10s >= limit_10s or self.used_order_1m >= limit_1m:
            raise UmRateLimitError(
                f"订单数额度已到顶：10s {self.used_order_10s}/{limit_10s}、"
                f"1m {self.used_order_1m}/{limit_1m}（来自响应头计数）⇒ 拒绝再下单",
                http_status=None)

    # -- 核心：签名请求 ------------------------------------------------------------
    def _request(self, method: str, path: str, pairs: Sequence[tuple[str, Any]] = (), *,
                 signed: bool = True, weight: int | None = None,
                 idempotent: bool | None = None, recv_window_ms: int | None = None,
                 headers: Mapping[str, str] | None = None) -> Any:
        """发一次请求。**签名串与实际发送串逐字节一致**（这是 `-1022` 的唯一根治办法）。

        - `idempotent=None` ⇒ GET 视为幂等（可自动重试），POST/DELETE 视为**非幂等**
          （失败不自动重发，转 `UmUnknownOutcome` 交给上层回查）。
        - 429/418/`-1003` ⇒ 登记全局封禁后退避（**不消耗**重试次数，与基类同策略）。
        - 503 + "unknown error…" ⇒ `UmUnknownOutcome`（官方：执行状态 UNKNOWN，可能已成功）。
        """
        m = method.upper()
        if idempotent is None:
            idempotent = m == "GET"
        w = self.weight_of(m, path, pairs) if weight is None else int(weight)
        url = self.base_url + path
        payload = ""
        if signed:
            self._require_credentials()
            rw = self._check_recv_window(
                self.recv_window_ms if recv_window_ms is None else recv_window_ms)
            allp = list(pairs) + [("recvWindow", rw), ("timestamp", self.now_ms())]
            payload = encode_payload(allp)
            payload = f"{payload}&signature={sign_payload(self._api_secret, payload)}"
        else:
            payload = encode_payload(pairs)

        hdrs = {"X-MBX-APIKEY": self._api_key} if signed else {}
        if headers:
            hdrs.update(dict(headers))

        last_exc: Exception | None = None
        attempt = 0
        ban_waits = 0
        while attempt <= self.retry:
            left = self._left()
            if left <= 0:
                raise CryptoBudgetError(f"取数超预算（{self.budget_s:.0f}s）：{m} {path}")
            if self.ban_guard:
                self._wait_ban(f"{m} {path}")                  # 复用基类：全局封禁等待
            if self.throttle and w:
                self.throttle_waited_s += self._bucket.acquire(w, deadline=self._deadline)
                self.weight_used += w
            self.calls += 1
            try:
                # ⚠️ 原样发送已签名串：GET 拼在 URL 后，POST/DELETE 作为 form body
                if m == "GET":
                    r = self._s.get(f"{url}?{payload}" if payload else url,
                                    timeout=self.timeout, headers=hdrs)
                elif m in ("POST", "DELETE", "PUT"):
                    r = self._s.request(m, url, data=payload,
                                        headers={**hdrs,
                                                 "Content-Type": "application/x-www-form-urlencoded"},
                                        timeout=self.timeout)
                else:                                          # pragma: no cover
                    raise UmConfigError(f"不支持的方法 {m}")
            except Exception as e:                             # 连接/超时/SSL …
                last_exc = e
                msg = self._redact(f"{type(e).__name__}: {e}")
                if not idempotent:
                    raise UmUnknownOutcome(
                        f"{m} {path} 网络失败，**执行状态未知**（可能已成交）：{msg}",
                    ) from None
                attempt += 1
                if attempt <= self.retry:
                    time.sleep(min(self.backoff[min(attempt - 1, len(self.backoff) - 1)],
                                   max(0.0, self._left())))
                continue

            self._note_usage(getattr(r, "headers", {}) or {})
            self.call_log.append({"method": m, "path": path, "weight": w,
                                  "status": getattr(r, "status_code", None)})
            status = int(getattr(r, "status_code", 0) or 0)
            text = getattr(r, "text", "") or ""
            if 200 <= status < 300:
                try:
                    data = r.json() if text.strip() else {}
                except Exception:
                    raise UmProtocolError(
                        f"{m} {path} 返回 2xx 但响应体不是 JSON（前 200 字符）："
                        f"{self._redact(text[:200])}") from None
                # 🔴 `code` 可能是**字符串** `"200"`（2026-11-11 testnet 实测：`DELETE
                #    /fapi/v1/algoOrder` 成功回 `{"code": "200", "msg": "success"}`）——
                #    旧写法 `not in (None, 200)` 对字符串不成立 ⇒ **撤单成功却抛
                #    `UmUnknownCode [200 UNRECOGNIZED] success`**，调用方把每张撤单都记成失败
                #    （幂等/清孤儿单表面全红）。这里先归一再比。
                _code_raw = data.get("code") if isinstance(data, dict) else None
                _code_int = _as_int(_code_raw) if _code_raw is not None else None
                if isinstance(data, dict) and "code" in data and _code_int not in (None, 200):
                    # 2xx + 非 200 的业务码：某些实现会这样回错误（保守按错误处理）
                    raise make_api_error(_code_int, str(data.get("msg", "")),
                                         http_status=status, ctx=f"{m} {path}")
                return data

            code, msg = _extract_error(text)
            # ① 限流封禁：429 / 418 / -1003 ⇒ 全局退避，不消耗重试次数
            if status in (418, 429) or code == -1003:
                ban_waits += 1
                self.bans += 1
                self._register_ban(r, f"{m} {path}")
                if ban_waits > BAN_MAX_WAITS:
                    raise UmRateLimitError(
                        f"{m} {path} 连续 {ban_waits} 次命中限流封禁（已登记解封时刻），本轮停止",
                        code=code, http_status=status)
                continue
            # ② 官方 503 变体：unknown error ⇒ 执行状态未知（非幂等 ⇒ 绝不重发）
            if status == 503 and UNKNOWN_OUTCOME_MARK in (msg or "").lower():
                err = UmUnknownOutcome(
                    f"{m} {path} HTTP 503 unknown error ⇒ **执行状态未知**（官方：可能已成功，"
                    f"须先查询再决定是否重发）", code=code, http_status=status)
                if not idempotent:
                    raise err
                last_exc = err
                attempt += 1
                continue
            # ③ 有结构化错误码 ⇒ 分类
            if code is not None:
                err = make_api_error(code, msg, http_status=status, ctx=f"{m} {path}")
                if not idempotent:
                    raise err
                if not err.retryable:
                    raise err
                last_exc = err
                attempt += 1
                if attempt <= self.retry:
                    time.sleep(min(self.backoff[min(attempt - 1, len(self.backoff) - 1)],
                                   max(0.0, self._left())))
                continue
            # ④ 无码（HTML/WAF/网关页）⇒ 协议错，fail-closed；5xx 且幂等才重试
            if 500 <= status < 600 and idempotent:
                last_exc = UmProtocolError(
                    f"{m} {path} HTTP {status}（无结构化错误码）：{self._redact(text[:160])}",
                    http_status=status)
                attempt += 1
                if attempt <= self.retry:
                    time.sleep(min(self.backoff[min(attempt - 1, len(self.backoff) - 1)],
                                   max(0.0, self._left())))
                continue
            raise UmProtocolError(
                f"{m} {path} 返回 HTTP {status} 且无可解析错误码（fail-closed）："
                f"{self._redact(text[:200])}", http_status=status)
        raise UmError(f"{m} {path} 重试 {self.retry} 次仍失败：{self._redact(str(last_exc))}")

    # -- 公共只读端点 --------------------------------------------------------------
    def server_time(self) -> int:
        data = self._request("GET", "/fapi/v1/time", signed=False)
        try:
            return int(data["serverTime"])
        except (KeyError, TypeError, ValueError):
            raise UmProtocolError(f"/fapi/v1/time 返回异常：{data!r}") from None

    def exchange_info(self, *, refresh: bool = False) -> dict:
        if refresh or not self.symbols:
            data = self._request("GET", "/fapi/v1/exchangeInfo", signed=False)
            if not isinstance(data, dict) or not data.get("symbols"):
                raise UmProtocolError("exchangeInfo 缺 symbols")
            self.symbols = {s.get("symbol"): s for s in data["symbols"]}
        return {"symbols": list(self.symbols.values())}

    def symbol_info(self, symbol: str, *, refresh: bool = False) -> dict:
        self.exchange_info(refresh=refresh)
        info = self.symbols.get(symbol)
        if not info:
            raise UmConfigError(f"exchangeInfo 里没有 {symbol!r}（先 refresh 或者拼写错误）")
        return info

    def account(self) -> dict:
        return self._request("GET", "/fapi/v2/account")

    def balance(self) -> list:
        return self._request("GET", "/fapi/v2/balance")

    def position_risk(self, symbol: str | None = None) -> list:
        pairs = [("symbol", symbol)] if symbol else []
        return self._request("GET", "/fapi/v2/positionRisk", pairs)

    def funding_rate(self, symbol: str, *, start_ms: int | None = None,
                     end_ms: int | None = None, limit: int = 1000,
                     max_pages: int = 20) -> list:
        """**资金费费率**历史（`GET /fapi/v1/fundingRate`，公开端点，无需签名）。

        ⚠️ **必须 `signed=False`**（2026-11-04 实测踩到）：`_request` 的缺省是 `signed=True`，
        而本端点是**公开**的 —— 按签名发会先撞 `_require_credentials()`（无 key 环境直接
        `UmConfigError`），而且对公开端点做签名没有任何意义。

        ## 与 `income()` 的分工（别混，混了就是口径错）

        * 本方法 = **费率**（`fundingRate`，无量纲小数），是**策略特征**的原料
          （`funding_3d` = 窗口内费率求和，回测侧正本
          `apps\\strategy\\sources.py::_crypto_cols_sql` 的 `fa` CTE）。
        * `income()` = **支付金额**（`income`，USDT），含仓位大小与标记价 ⇒ **不能**拿来当费率。

        ## 官方语义（2026-11-04 取到正文，落盘 `工作区\\funding3d实盘_20261104\\_docs_fundingrate.txt`）

        * `startTime` / `endTime` 都是 **INCLUSIVE**；`limit` 缺省 100、上限 1000；
        * 不传时间 ⇒ 返回**最近 200 条**；
        * 区间内笔数 > `limit` ⇒ 返回 `startTime + limit` 那一段（即**向前翻页**，不是截断尾部）；
        * `rateType` ∈ {`Regular`, `Special`}（`Special` = 股票分红带来的**额外**费率）——
          本方法**不筛**，原样返回（回测侧 тоже不筛，筛了就对不上）；
        * **限频不是 weight**：官方原文 "share **500/5min/IP** rate limit with
          `GET /fapi/v1/fundingInfo`" ⇒ `WEIGHTS` 里按 1 记（IP weight 口径）；
          另有一层 500/5min 的**请求数**限制，本方法的调用量（每日 ≤ 数百次）远低于它。

        ## 分页

        给 `start_ms` 就从头逐段取满（每段 +`limit` 往前推），触顶 `max_pages` **抛**
        （`UmConfigError`，不静默截断）。不给 `start_ms` ⇒ 单次请求（最近 `limit` 条）。

        ⚠️ 返回**交易所原样行**（`symbol`/`fundingRate`(字符串)/`fundingTime`(毫秒)/
        `markPrice`/`rateType`）—— 归一化（毫秒→秒、字符串→float）在调用方做。
        """
        if not symbol:
            raise UmConfigError("funding_rate 必须给 symbol（该端点不支持全市场一次拉）")
        if limit < 1 or limit > 1000:
            raise UmConfigError(f"funding_rate.limit 必须在 1..1000（收到 {limit}）")
        if start_ms is None:
            pairs = [("symbol", symbol), ("limit", int(limit))]
            if end_ms is not None:
                pairs.append(("endTime", int(end_ms)))
            return self._request("GET", "/fapi/v1/fundingRate", pairs, signed=False)
        start = int(start_ms)
        end = int(end_ms) if end_ms is not None else int(time.time() * 1000)
        if start > end:
            raise UmConfigError(f"funding_rate: start_ms({start}) > end_ms({end})")
        out: list = []
        cur = start
        pages = 0
        while cur <= end:
            pages += 1
            if pages > max_pages:
                raise UmConfigError(
                    f"funding_rate 分页触顶（{max_pages} 段，已取 {len(out)} 行）—— "
                    f"不静默截断：把 max_pages 调大或缩小时间区间")
            rows = self._request("GET", "/fapi/v1/fundingRate",
                                 [("symbol", symbol), ("startTime", cur),
                                  ("endTime", end), ("limit", int(limit))],
                                 signed=False) or []
            if not rows:
                break
            out.extend(rows)
            if len(rows) < int(limit):
                break
            last = int(rows[-1].get("fundingTime") or 0)
            if last <= 0:
                raise UmProtocolError(f"funding_rate 返回行缺 fundingTime：{rows[-1]!r}")
            cur = last + 1                     # 官方 INCLUSIVE ⇒ 下一页从 +1ms 起，避免重复
        return out

    def income(self, *, symbol: str | None = None, income_type: str | None = None,
               start_ms: int | None = None, end_ms: int | None = None,
               limit: int = 1000, max_pages: int = 200) -> list:
        """资金流水（`GET /fapi/v1/income`）—— **资金费**就在这里。

        ## 为什么必须有它（DEF-20261031-15，2026-11-01）

        实盘台账此前**不计资金费**（`funding` 恒 0），而回测按真实费率表计（2026 窗口 −5,543 U）。
        没有这个端点就拉不到 `FUNDING_FEE` 流水，两边口径永远对不上。
        `income_type="FUNDING_FEE"` 只取资金费；不传则返回全部类型（含 `COMMISSION` / `TRANSFER`）。

        ## 分页

        官方限制与 `userTrades` 同款（≤7 天窗口、单次 ≤1000）。这里按时间滑窗**逐段取满**再拼，
        停在"某段返回 < limit"或滑到 `end_ms`；`max_pages` 是死循环保护（不静默截断：
        触顶时**抛** `UmConfigError`，让调用方知道数据不全）。

        ⚠️ 返回的是**交易所原样行**（`incomeType` / `income` / `asset` / `time` / `tranId` / `symbol`），
        不做单位换算 —— 换算/去重是 `ledger.record_funding` 的事。
        """
        if limit < 1 or limit > 1000:
            raise UmConfigError(f"income.limit 必须在 1..1000（收到 {limit}）")
        end = int(end_ms if end_ms is not None else time.time() * 1000)
        start = int(start_ms if start_ms is not None else end - USER_TRADES_MAX_WINDOW_MS)
        if start > end:
            raise UmConfigError(f"start_ms({start}) > end_ms({end})")
        out: list = []
        cur = start
        pages = 0
        while cur <= end:
            pages += 1
            if pages > max_pages:
                raise UmConfigError(
                    f"income 分页触顶（{max_pages} 段，已取 {len(out)} 行）—— "
                    f"窗口 [{start},{end}] 太大或资金费太密，请缩小窗口")
            seg_end = min(cur + USER_TRADES_MAX_WINDOW_MS, end)
            pairs: list[tuple[str, Any]] = []
            if symbol:
                pairs.append(("symbol", symbol))
            if income_type:
                pairs.append(("incomeType", income_type))
            pairs += [("startTime", cur), ("endTime", seg_end), ("limit", int(limit))]
            rows = self._request("GET", "/fapi/v1/income", pairs) or []
            out.extend(rows)
            if len(rows) < limit:
                cur = seg_end + 1              # 本段取完，滑到下一段
            else:
                last = int(rows[-1].get("time") or seg_end)
                cur = max(last, cur) + 1       # 段内可能还有 ⇒ 从最后一条之后接着取
        return out

    def open_orders(self, symbol: str | None = None) -> list:
        pairs = [("symbol", symbol)] if symbol else []
        return self._request("GET", "/fapi/v1/openOrders", pairs)

    def user_trades(self, symbol: str, *, start_ms: int | None = None, end_ms: int | None = None,
                    from_id: int | None = None, limit: int = 1000) -> list:
        """成交明细（自动按 **≤7 天** 窗口切分；官方限制见 `USER_TRADES_MAX_*`）。

        ⚠️ `fromId` 不能与 `startTime/endTime` 同发（官方）⇒ 给了 `from_id` 就走单次查询。
        """
        if limit < 1 or limit > 1000:
            raise UmConfigError(f"userTrades.limit 必须在 1..1000（收到 {limit}）")
        if from_id is not None:
            if start_ms or end_ms:
                raise UmConfigError("fromId 不能与 startTime/endTime 同发（官方限制）")
            return self._request("GET", "/fapi/v1/userTrades",
                                 [("symbol", symbol), ("fromId", int(from_id)),
                                  ("limit", int(limit))])
        if start_ms is None and end_ms is None:
            return self._request("GET", "/fapi/v1/userTrades",
                                 [("symbol", symbol), ("limit", int(limit))])
        end = int(end_ms if end_ms is not None else int(time.time() * 1000))
        start = int(start_ms if start_ms is not None else end - USER_TRADES_MAX_WINDOW_MS)
        if start > end:
            raise UmConfigError(f"start_ms({start}) > end_ms({end})")
        now = int(time.time() * 1000)
        if now - start > USER_TRADES_MAX_LOOKBACK_MS:
            raise UmConfigError(
                f"start_ms 距今超过 90 天（官方：userTrades 只支持近 3 个月）")
        out: list = []
        cur = start
        while cur < end:
            chunk_end = min(cur + USER_TRADES_MAX_WINDOW_MS - 1, end)
            out.extend(self._request("GET", "/fapi/v1/userTrades",
                                     [("symbol", symbol), ("startTime", cur),
                                      ("endTime", chunk_end), ("limit", int(limit))]))
            cur = chunk_end + 1
        return out

    # -- 交易端点 ------------------------------------------------------------------
    def query_order(self, symbol: str, *, order_id: int | None = None,
                    orig_client_order_id: str | None = None) -> dict | None:
        """按 `orderId` 或 `origClientOrderId` 查一单；`-2013` ⇒ 返回 `None`（**不是异常**）。

        这是幂等回查的核心：它把"交易所到底有没有这一单"变成一个确定的布尔。
        """
        if order_id is None and not orig_client_order_id:
            raise UmConfigError("query_order 需要 order_id 或 orig_client_order_id")
        pairs: list[tuple[str, Any]] = [("symbol", symbol)]
        if order_id is not None:
            pairs.append(("orderId", int(order_id)))
        else:
            pairs.append(("origClientOrderId", orig_client_order_id))
        try:
            return self._request("GET", "/fapi/v1/order", pairs)
        except UmNoSuchOrder:
            return None

    def place_order(self, *, symbol: str, side: str, order_type: str,
                    new_client_order_id: str, quantity: Decimal | None = None,
                    price: Decimal | None = None, time_in_force: str | None = None,
                    position_side: str | None = None, reduce_only: bool | None = None,
                    close_position: bool | None = None, stop_price: Decimal | None = None,
                    working_type: str | None = None, price_protect: bool | None = None,
                    new_order_resp_type: str = "RESULT", recv_window_ms: int | None = None,
                    allow_retry: bool = True) -> PlaceResult:
        """下单（**必须**由调用方给 `new_client_order_id`；网络失败绝不产生第二单）。

        幂等收敛顺序（详见模块头 §3）：
        1. 首次 POST 失败（网络/503-unknown）⇒ 先 `query_order(origClientOrderId=cid)`
           - 查到 ⇒ 直接返回（`dedupe="query_after_ambiguous"`，POST 只发生过 1 次）
           - 明确 `-2013` ⇒ 才重发一次，**沿用同一个 cid**
        2. 服务端 `-4116`（重复 cid）⇒ 回查后返回已有单（`dedupe="duplicate_cid"`）
        3. 回查之后仍 ambiguous ⇒ `UmUnknownOutcome`（把 cid 带出去，交人工/对账收敛）
        """
        if not valid_client_order_id(new_client_order_id):
            raise UmConfigError(
                f"new_client_order_id 非法（官方规则 ^[\\.A-Z:/a-z0-9_-]{{1,36}}$）："
                f"{new_client_order_id!r} —— 必须由调用方给出，本模块不自动生成")
        # 🔴 探针纵深防御（DEF-20261111-21）：非探针客户端 = 空操作（生产零影响）。
        self._refuse_if_probe_on_live()
        m = order_type.upper()
        pairs: list[tuple[str, Any]] = [("symbol", symbol), ("side", side.upper()), ("type", m),
                                        ("newClientOrderId", new_client_order_id)]
        if quantity is not None:
            pairs.append(("quantity", quantity))
        if price is not None:
            pairs.append(("price", price))
        if time_in_force:
            pairs.append(("timeInForce", time_in_force.upper()))
        if position_side:
            pairs.append(("positionSide", position_side.upper()))
        if reduce_only is not None:
            pairs.append(("reduceOnly", bool(reduce_only)))
        if close_position is not None:
            pairs.append(("closePosition", bool(close_position)))
        if stop_price is not None:
            pairs.append(("stopPrice", stop_price))
        if working_type:
            pairs.append(("workingType", working_type.upper()))
        if price_protect is not None:
            pairs.append(("priceProtect", bool(price_protect)))
        if new_order_resp_type:
            pairs.append(("newOrderRespType", new_order_resp_type.upper()))

        self._check_order_budget()
        res = PlaceResult(order={}, client_order_id=new_client_order_id)
        try:
            res.order = self._request("POST", "/fapi/v1/order", pairs,
                                      recv_window_ms=recv_window_ms)
            res.post_attempts = 1
            return res
        except UmDuplicateClientOrderId:
            # 幂等命中：这一单其实已经在了（同 cid 在挂单里）⇒ 回查返回，不制造第二单
            existing = self.query_order(symbol, orig_client_order_id=new_client_order_id)
            if existing is None:
                raise UmDuplicateClientOrderId(
                    f"-4116 重复 cid 但回查不到 {new_client_order_id!r}：状态自相矛盾，"
                    f"拒绝猜测（fail-closed）", code=-4116)
            res.order, res.dedupe = existing, "duplicate_cid"
            res.post_attempts = 1
            res.recovered_via = "/fapi/v1/order?origClientOrderId="
            return res
        except UmUnknownOutcome as e:
            res.ambiguous_errors.append(f"{type(e).__name__}: {e.msg}")
            existing = self.query_order(symbol, orig_client_order_id=new_client_order_id)
            if existing is not None:
                res.order, res.dedupe = existing, "query_after_ambiguous"
                res.post_attempts = 1
                res.recovered_via = "/fapi/v1/order?origClientOrderId="
                return res
            if not allow_retry:
                raise UmUnknownOutcome(
                    f"{e.msg}；回查确认**当前不存在**该 cid，但调用方禁止重试 ⇒ 停止（cid="
                    f"{new_client_order_id}）") from None
            res.post_attempts = 2
            try:
                res.order = self._request("POST", "/fapi/v1/order", pairs,
                                          recv_window_ms=recv_window_ms)
                res.dedupe = "retry_after_not_found"
                return res
            except UmDuplicateClientOrderId:
                existing = self.query_order(symbol, orig_client_order_id=new_client_order_id)
                if existing is None:
                    raise
                res.order, res.dedupe = existing, "duplicate_cid"
                res.recovered_via = "/fapi/v1/order?origClientOrderId="
                return res
            except UmUnknownOutcome as e2:
                res.ambiguous_errors.append(f"{type(e2).__name__}: {e2.msg}")
                raise UmUnknownOutcome(
                    f"重发后仍不明（cid={new_client_order_id}）：请用 query_order(origClientOrderId=) "
                    f"或对账收敛；{e2.msg}") from None

    def test_order(self, **kw: Any) -> dict:
        """`/fapi/v1/order/test`：**只校验参数，不下单**。用作上线前的干跑。

        ⚠️ 它**不**经过 `place_order` 的幂等逻辑（本来就没有落地风险）；官方语义是
        "校验签名/参数/风控过滤器后立刻返回 `{}`"。
        """
        return self._test_order_impl(**kw)

    def _test_order_impl(self, *, symbol: str, side: str, order_type: str,
                         new_client_order_id: str = "dryrun",
                         quantity: Decimal | None = None, price: Decimal | None = None,
                         time_in_force: str | None = None, position_side: str | None = None,
                         reduce_only: bool | None = None, **kw: Any) -> dict:
        pairs: list[tuple[str, Any]] = [("symbol", symbol), ("side", side.upper()),
                                        ("type", order_type.upper()),
                                        ("newClientOrderId", new_client_order_id)]
        if quantity is not None:
            pairs.append(("quantity", quantity))
        if price is not None:
            pairs.append(("price", price))
        if time_in_force:
            pairs.append(("timeInForce", time_in_force.upper()))
        if position_side:
            pairs.append(("positionSide", position_side.upper()))
        if reduce_only is not None:
            pairs.append(("reduceOnly", bool(reduce_only)))
        return self._request("POST", "/fapi/v1/order/test", pairs)

    def place_algo_stop(self, *, symbol: str, side: str, quantity, trigger_price,
                        client_algo_id: str, reduce_only: bool = True,
                        working_type: str = "MARK_PRICE",
                        close_position: bool = False) -> dict:
        """**交易所侧条件单**（`STOP_MARKET`）—— 走 **Algo Order** 端点。

        ## 为什么不能用 `/fapi/v1/order`（2026-11-01 实测 + 官方公告）

        币安 USDⓈ-M 期货在 **2025-12-09** 把 `STOP_MARKET` / `TAKE_PROFIT` 从
        `POST /fapi/v1/order` **迁到 Algo Order 端点**，旧端点回：

            -4120 STOP_ORDER_SWITCH_ALGO
            Order type not supported for this endpoint. Please use the Algo Order API endpoints instead.

        实际踩到：`protective_stops.ensure()` 用旧端点给 4 个持仓挂兜底止损，**4/4 全部被拒**，
        而 `audit()` 报 `n_protected=0` —— 也就是"以为挂了、其实一张都没挂"。
        参考：[Binance Algo Order 迁移](https://github.com/MankhongGarden/binance-futures-algo-endpoint-migration)、
        [nautilus_trader #3287](https://github.com/nautechsystems/nautilus_trader/issues/3287)。

        ## 参数要点（实测踩过的两个坑）

        * 价格/数量**必须是 `Decimal` 或 `str`** —— 传 `float` 会被本模块的入参校验拒
          （`参数 x 是 float`）。
        * `triggerPrice` 必须**按该符号 `PRICE_FILTER.tickSize` 量化**，否则
          `-1111 BAD_PRECISION`（实测：RUNEUSDT 传 0.61899 ⇒ 拒；量化到 0.6189 ⇒ 成功）。

        返回交易所原样 dict（含 `algoId` / `algoStatus`）。

        ## `close_position=True`（2026-11-11，老板令：策略止损单即唯一止损）

        **整仓止损**走这条：挂单时**不传 `quantity`、不传 `reduceOnly`**，改传
        `closePosition=true` —— 二者**互斥**（官方参数表：`quantity` 仅在
        `closePosition != true` 时必填；`closePosition` 与 `reduceOnly` 不可同时为真）。
        语义差别是硬的：`closePosition=true` 触发时**平掉该标的整个持仓**
        （数量由交易所去查），而 `quantity+reduceOnly` 只平指定数量。

        ⚠️ 交易所对 `closePosition=true` 还有一条**每方向每类型只允许一张**的限制
        ⇒ 换价位必须先撤再挂（调用方负责幂等，见 `magic.sync_signal_stops`）。
        来源：[binxr `futures_place_algo_order`](https://rdrr.io/cran/binxr/man/futures_place_algo_order.html)
        （`quantity` 明确写 "Omit only when `close_position` is TRUE"）、
        [mcp-binance-futures `place_order`](https://glama.ai/mcp/servers/Muvon/mcp-binance-futures/tools/place_order)
        （"Binance allows at most 1 active close_position=True order per type per direction"）。
        🔴 官方开发者文档页本次**取不到**（403 / 超时），故以这两份第三方文档 + **testnet 实打**为准
        —— 部署前必须实打一张验证（见 `工作区\\实盘止损挂单_20261111\\` 报告 §未验证）。
        """
        if not valid_client_order_id(client_algo_id):
            raise UmConfigError(f"clientAlgoId 非法：{client_algo_id!r}")
        # 🔴 探针纵深防御（DEF-20261111-21）：非探针客户端 = 空操作。
        self._refuse_if_probe_on_live()
        tp = trigger_price if isinstance(trigger_price, Decimal) else Decimal(str(trigger_price))
        pairs: list[tuple[str, Any]] = [
            ("algoType", "CONDITIONAL"), ("symbol", symbol), ("side", side.upper()),
            ("type", "STOP_MARKET"), ("triggerPrice", tp),
            ("workingType", working_type.upper()), ("clientAlgoId", client_algo_id),
        ]
        if close_position:
            # 🔴 整仓止损：只给 closePosition，**不带 quantity / reduceOnly**（二者互斥）
            pairs.append(("closePosition", True))
        else:
            q = quantity if isinstance(quantity, Decimal) else Decimal(str(quantity))
            pairs.append(("quantity", q))
            if reduce_only is not None:
                pairs.append(("reduceOnly", bool(reduce_only)))
        return self._request("POST", "/fapi/v1/algoOrder", pairs)

    def cancel_algo_order(self, *, algo_id: int | None = None,
                          client_algo_id: str | None = None) -> dict:
        """撤条件单（`DELETE /fapi/v1/algoOrder`）。`algoId` 与 `clientAlgoId` 二选一。"""
        if algo_id is None and not client_algo_id:
            raise UmConfigError("cancel_algo_order 需要 algo_id 或 client_algo_id")
        pairs: list[tuple[str, Any]] = []
        if algo_id is not None:
            pairs.append(("algoId", int(algo_id)))
        else:
            pairs.append(("clientAlgoId", client_algo_id))
        return self._request("DELETE", "/fapi/v1/algoOrder", pairs)

    def open_algo_orders(self) -> list:
        """当前挂着的条件单（`GET /fapi/v1/openAlgoOrders`）—— 兜底止损的"看得见"入口。"""
        r = self._request("GET", "/fapi/v1/openAlgoOrders", [])
        if isinstance(r, dict):
            return r.get("orders") or []
        return r or []

    def all_algo_orders(self, symbol: str, *, start_ms: int | None = None,
                        end_ms: int | None = None, limit: int = 100,
                        algo_status: str | None = None) -> list:
        """条件单**历史**（`GET /fapi/v1/allAlgoOrders`）—— 含已撤销 / 已触发的。

        ## 为什么需要它（2026-11-13，DEF-20261113-06）

        `open_algo_orders()` 只看得见**还挂着**的单。条件单被触发后从该列表消失，
        同时交易所在触发那一刻**自己**生成一张真实订单 —— 成交回报（`userTrades`）里只有
        那个真实订单的 `orderId`，没有 `clientOrderId`。于是 `tick.sync_fills` 反查不到
        `client_order_id`，对账把这笔成交判成 `EXTRA_ORDER`（"有人绕过引擎动账户"）。
        要把它归回我方账，只能从**条件单历史**里拿 `actualOrderId`（真实订单号）
        与 `clientAlgoId`（我方 cid 前缀）的对应关系。

        ## 2026-11-13 testnet 实测（只读）

        * `symbol` + `limit`（1..1000）、`startTime`/`endTime`、`algoStatus` **都被接受**；
        * 返回**含 `algoStatus=CANCELED`** 的行（`openAlgoOrders` 里看不到）；
        * `/fapi/v1/historicalAlgoOrders` 与 `/fapi/v1/algoOrders` 都是 `-5000 UNRECOGNIZED`
          （这两个路径**不存在**，别再试）。

        ⚠️ `actualOrderId` 在**未触发**时是空串（实测 8/8 条 CANCELED 全空）。触发后是否
        一定填真实订单号、且该号与 `userTrades.orderId` 相同 —— **未在真实触发上验证**
        （见 `工作区\\实盘C13上线与最小仓演练_20261113\\C13上线与演练_20261113.md` §未验证）。
        ⇒ 调用方必须 **fail-closed**：拿不到非空且能对上的 `actualOrderId` 就照旧当来源不明，
        绝不许"猜一个 cid 填进去"。
        """
        if limit < 1 or limit > 1000:
            raise UmConfigError(f"allAlgoOrders.limit 必须在 1..1000（收到 {limit}）")
        if start_ms is not None and end_ms is not None and int(start_ms) > int(end_ms):
            raise UmConfigError(f"start_ms({start_ms}) > end_ms({end_ms})")
        pairs: list[tuple[str, Any]] = [("symbol", symbol), ("limit", int(limit))]
        if start_ms is not None:
            pairs.append(("startTime", int(start_ms)))
        if end_ms is not None:
            pairs.append(("endTime", int(end_ms)))
        if algo_status:
            pairs.append(("algoStatus", str(algo_status).upper()))
        r = self._request("GET", "/fapi/v1/allAlgoOrders", pairs)
        if isinstance(r, dict):
            return r.get("orders") or []
        return r or []

    def cancel_order(self, symbol: str, *, order_id: int | None = None,
                     orig_client_order_id: str | None = None) -> dict:
        """撤单；`orderId` 与 `origClientOrderId` 二选一（官方）。"""
        if order_id is None and not orig_client_order_id:
            raise UmConfigError("cancel_order 需要 order_id 或 orig_client_order_id")
        pairs: list[tuple[str, Any]] = [("symbol", symbol)]
        if order_id is not None:
            pairs.append(("orderId", int(order_id)))
        else:
            pairs.append(("origClientOrderId", orig_client_order_id))
        return self._request("DELETE", "/fapi/v1/order", pairs, idempotent=False)

    def set_leverage(self, symbol: str, leverage: int) -> dict:
        if not (1 <= int(leverage) <= 125):
            raise UmConfigError(f"leverage 必须在 1..125（收到 {leverage}）")
        return self._request("POST", "/fapi/v1/leverage",
                             [("symbol", symbol), ("leverage", int(leverage))])

    def set_margin_type(self, symbol: str, margin_type: str) -> dict:
        """`POST /fapi/v1/marginType` —— 设该 symbol 的保证金模式（`ISOLATED` / `CROSSED`）。

        ## 为什么必须有它（2026-11-02 交易口径统一 P4，缺陷单 20261102-01）

        回测按**逐仓**建模（`engine_crypto.rs` 的强平判据与 `liq_forfeit_margin` 都是逐仓语义），
        而本仓此前**一处都没有调用** `/fapi/v1/marginType` ⇒ 下单后完全继承交易所既有设置
        （开户默认 CROSSED）⇒ 回测的强平/亏损读数与实盘不是一个形状。

        ## 语义细节（官方文档，写进代码免得再查）

        · `ISOLATED` = 逐仓（每仓独立钱包，单仓爆仓不传染）；
        · **有持仓或挂单时改不了** ⇒ 调用失败是**正常可能**，调用方必须用
          "回读 `positionRisk.marginType`"确认，而不是信本次调用的返回值；
        · `-4046 NO_NEED_TO_CHANGE_MARGIN_TYPE` = **已经是目标模式** ⇒ 按**成功**处理
          （只识别这一个码，其余错误照旧 fail-closed）。
        """
        mt = str(margin_type).strip().upper()
        if mt not in ("ISOLATED", "CROSSED"):
            raise UmConfigError(f"marginType 只能是 ISOLATED / CROSSED（收到 {margin_type!r}）")
        try:
            return self._request("POST", "/fapi/v1/marginType",
                                 [("symbol", symbol), ("marginType", mt)])
        except UmApiError as e:
            if getattr(e, "code", None) == -4046:   # 已经是目标模式
                return {"symbol": symbol, "marginType": mt, "noop": True}
            raise


# ---------------------------------------------------------------- 小工具

def _as_int(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _extract_error(text: str) -> tuple[int | None, str]:
    """从响应体里挖 `(code, msg)`；不是 JSON 就返回 `(None, 原文前缀)`。"""
    t = (text or "").strip()
    if t.startswith("{"):
        try:
            d = json.loads(t)
            if isinstance(d, dict):
                return _as_int(d.get("code")), str(d.get("msg", ""))
        except json.JSONDecodeError:
            pass
    return None, t[:400]


def redact_obj(obj: Any, secrets: Iterable[str]) -> Any:
    """递归把凭据从**任何**输出结构里抹掉（CLI `--json` 出口用）。"""
    ss = [s for s in secrets if s and len(s) >= 6]

    def _r(v: Any) -> Any:
        if isinstance(v, str):
            for s in ss:
                v = v.replace(s, "***")
            return v
        if isinstance(v, dict):
            return {k: _r(x) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            return [_r(x) for x in v]
        return v

    return _r(obj)


def trade_allowed() -> bool:
    """交易开关：环境变量 `ADATA_UM_ALLOW_TRADE=1`（缺省关闭 = fail-closed）。"""
    return (os.environ.get(ENV_ALLOW_TRADE) or "").strip().lower() in ("1", "true", "yes", "on")


# ---------------------------------------------------------------- CLI

def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="binance_um.py",
        description="Binance U 本位合约私有端点客户端（testnet/live）。只读命令默认可用；"
                    "交易命令需 --allow-trade + 环境变量 ADATA_UM_ALLOW_TRADE=1。")
    p.add_argument("--env", default="testnet", choices=sorted(ENVS), help="环境（默认 testnet）")
    p.add_argument("--json", action="store_true", help="输出 JSON envelope")
    p.add_argument("--allow-trade", action="store_true",
                   help="允许发送交易类请求（还需 ADATA_UM_ALLOW_TRADE=1）")
    p.add_argument("--recv-window", type=int, default=RECV_WINDOW_DEFAULT_MS,
                   help=f"recvWindow 毫秒（缺省 {RECV_WINDOW_DEFAULT_MS}，上限 60000）")
    sub = p.add_subparsers(dest="cmd", required=True)

    def _common(sp: argparse.ArgumentParser) -> argparse.ArgumentParser:
        """让 `--json/--env/--allow-trade/--recv-window` 在**子命令之后**也能用。

        ⚠️ 用 `default=argparse.SUPPRESS`：否则子解析器的默认值会把主解析器给出的值覆盖掉
        （argparse 经典坑）⇒ `--json status` 会变成非 JSON。
        """
        sp.add_argument("--env", default=argparse.SUPPRESS, choices=sorted(ENVS))
        sp.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
        sp.add_argument("--allow-trade", action="store_true", default=argparse.SUPPRESS)
        sp.add_argument("--recv-window", type=int, default=argparse.SUPPRESS)
        return sp

    _common(sub.add_parser("status", help="连通性 + 时间偏差 + 限频额度（只读）"))
    _common(sub.add_parser("sync-time", help="采样 /fapi/v1/time 并打印偏差（只读）"))
    _common(sub.add_parser("account", help="账户权益（只读）"))
    _common(sub.add_parser("balance", help="分币种余额（只读）"))
    sp = _common(sub.add_parser("positions", help="持仓（只读）"))
    sp.add_argument("--symbol")
    sp = _common(sub.add_parser("open-orders", help="当前挂单（只读；不给 --symbol 权重 40）"))
    sp.add_argument("--symbol")
    sp = _common(sub.add_parser("query-order", help="查单（只读）"))
    sp.add_argument("--symbol", required=True)
    sp.add_argument("--order-id", type=int)
    sp.add_argument("--client-order-id")
    sp = _common(sub.add_parser("trades", help="成交明细（只读）"))
    sp.add_argument("--symbol", required=True)
    sp.add_argument("--days", type=int, default=1, help="回溯天数（≤90，单次窗口自动切 7 天）")
    sp = _common(sub.add_parser("test-order",
                                help="下单预检 /fapi/v1/order/test（不下单，但需凭据+交易开关）"))
    sp.add_argument("--symbol", required=True)
    sp.add_argument("--side", required=True, choices=["BUY", "SELL"])
    sp.add_argument("--type", required=True, default="LIMIT")
    sp.add_argument("--qty", required=True)
    sp.add_argument("--price")
    sp.add_argument("--tif", default="GTC")
    return p


def _print(payload: dict, as_json: bool, secrets: Iterable[str]) -> None:
    safe = redact_obj(payload, secrets)
    if as_json:
        print(json.dumps(safe, ensure_ascii=False, indent=2, default=str))
        return
    for k, v in safe.items():
        if isinstance(v, (dict, list)):
            print(f"{k}: {json.dumps(v, ensure_ascii=False, default=str)[:400]}")
        else:
            print(f"{k}: {v}")


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        cli = UmClient(env=args.env, recv_window_ms=args.recv_window)
    except UmError as e:
        print(f"配置错误：{e}", file=sys.stderr)
        return 2
    secrets = [cli._api_key, cli._api_secret]
    trade_cmds = {"test-order"}
    if args.cmd in trade_cmds and not (args.allow_trade and trade_allowed()):
        print(f"拒绝：{args.cmd} 属交易类命令，需同时满足 --allow-trade 与 "
              f"{ENV_ALLOW_TRADE}=1（当前 allow_trade={args.allow_trade}, "
              f"env={trade_allowed()}）", file=sys.stderr)
        return 2
    try:
        if args.cmd == "status":
            t = cli.sync_time()
            out = {"env": cli.env, "base_url": cli.base_url,
                   "has_credentials": cli.has_credentials, **t.to_dict(),
                   "server_time": cli.server_time(),
                   "weight_used_local": cli.weight_used,
                   "throttle": cli.throttle, "proxy": cli.proxy,
                   "order_count_10s": cli.used_order_10s,
                   "order_count_1m": cli.used_order_1m}
        elif args.cmd == "sync-time":
            out = cli.sync_time().to_dict()
        elif args.cmd == "account":
            out = cli.account()
        elif args.cmd == "balance":
            out = {"balances": cli.balance()}
        elif args.cmd == "positions":
            out = {"positions": cli.position_risk(args.symbol)}
        elif args.cmd == "open-orders":
            out = {"open_orders": cli.open_orders(args.symbol)}
        elif args.cmd == "query-order":
            out = {"order": cli.query_order(args.symbol, order_id=args.order_id,
                                            orig_client_order_id=args.client_order_id)}
        elif args.cmd == "trades":
            end = int(time.time() * 1000)
            out = {"trades": cli.user_trades(args.symbol,
                                             start_ms=end - args.days * 86_400_000, end_ms=end)}
        elif args.cmd == "test-order":
            kw: dict[str, Any] = {"symbol": args.symbol, "side": args.side,
                                  "order_type": args.type, "quantity": Decimal(args.qty)}
            if args.price:
                kw["price"] = Decimal(args.price)
            if args.tif:
                kw["time_in_force"] = args.tif
            out = {"test_order": cli.test_order(**kw)}
        else:                                             # pragma: no cover
            print(f"未知命令 {args.cmd!r}", file=sys.stderr)
            return 2
        _print(out, args.json, secrets)
        return 0
    except UmConfigError as e:
        print(f"参数/配置错误：{cli._redact(str(e))}", file=sys.stderr)
        return 2
    except UmUnknownOutcome as e:
        print(f"执行状态未知（需回查/对账）：{cli._redact(str(e))}", file=sys.stderr)
        return 1
    except UmError as e:
        print(f"失败[{e.category}{'' if e.code is None else ' ' + str(e.code)}]："
              f"{cli._redact(str(e))}", file=sys.stderr)
        return 1
    except CryptoBudgetError as e:
        print(f"预算耗尽（本轮不做，下轮续）：{cli._redact(str(e))}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
