# -*- coding: utf-8 -*-
r"""加密归档源落地（Binance 官方公共数据归档 data.binance.vision → ducklake_crypto）
================================================================================

2026-10-15 新增（开发模式 D1，工单 `工作区\期货链路修复_20261014\交接工单_20261014.md` §5 D1，
老板 2026-10-14 22:45 已批）。**只接两样数据集**，`klines` 全史**不做**（工单明确）。

    数据集                    归档路径                                              落到哪
    metrics（统计族 5 分钟）  futures/um/**daily**/metrics/<SYM>/<SYM>-metrics-<D>.zip    新表 metrics_5m
    fundingRate（资金费）     futures/um/**monthly**/fundingRate/<SYM>/<SYM>-fundingRate-<YYYY-MM>.zip  既有表 funding（只补缺口）

为什么要接（源侧事实，详见 `.agents\docs\加密域数据源与完整性.md`）
------------------------------------------------------------------
统计族（持仓量 / 多空比 / 主动买卖）的 REST 端点 `/futures/data/*` **只有 30 天滚动窗口**
（实测 29 天 OK、30 天 `-1130`）⇒ **今天不落盘、明天永久拿不到**。官方归档是**唯一**打穿这道墙的
公开免费通路；`data.binance.vision` 免鉴权、不占 REST weight。

库外事实（联网查证，链接 + 本机实测；**未查证的项已显式标注**）
--------------------------------------------------------------
* 官方数据说明（URL 形态 / 发布节奏 / CHECKSUM / 归档会改历史）：
  <https://github.com/binance/binance-public-data>（README 全文已读）
  - 下载 URL：`https://data.binance.vision/data/<market>/<daily|monthly>/<dataset>/…`；
    daily **次日**可用、monthly **每月第一个周一**可用；
  - 每个 zip 同目录有 `<file>.zip.CHECKSUM`（sha256）；
  - README 的 `updates/` 表证明**归档会事后修订历史文件**（2022-08-08 kline、2022-04-21 aggTrades）
    ⇒ 本模块对 metrics 采用「按日 DELETE+INSERT」而不是「只插不改」，重跑即接受修订版。
* S3 列举入口（本机实测 200，**免鉴权**，无 CORS 头 —— 服务端脚本用不到）：
  `https://s3-ap-northeast-1.amazonaws.com/data.binance.vision?list-type=2&prefix=…&delimiter=/`
  ⚠️ `continuation-token` 是 base64（含 `+` `/` `=`）**必须 URL 编码**，否则 400（实测踩到）。
  ⚠️ 每页最多 1000 项，不翻页会静默截断（`.agents\docs\加密域数据源与完整性.md` §7 已记）。
* metrics CSV 逐列（8 列，`create_time` 是 `YYYY-MM-DD HH:MM:SS` 字符串、UTC）：
  `create_time,symbol,sum_open_interest,sum_open_interest_value,`
  `count_toptrader_long_short_ratio,sum_toptrader_long_short_ratio,count_long_short_ratio,`
  `sum_taker_long_short_vol_ratio`（本机 4 个日期实测，含 2020-09-01 与 2026-10-13，表头一致）
  - **288 行/日 = 5 分钟粒度**（实测：唯一时刻 288、间隔全 300s）。
  - ⚠️ **官方 README 没有逐列定义**（已读全文核实：README 只写了 aggTrades/klines/trades 的列）。
    列语义按命名与「和本库 REST 数据对拍」推定，证据见下一条 —— **属"推定 + 实证"，不是官方文档直述**。
  - 🔴 **本机对拍证据**（BTCUSDT 2026-10-12/10-13，库内 1h 行 vs 归档 5m 槽）：
    `sum_open_interest` 与库内 `open_interest`（period='1h'）在 **ts−5 分钟那个槽**上
    **逐位相同 43/48**（另 5 例是每日 00:00 行，需前一日归档文件 ⇒ 单日文件里查不到），
    最大相对差 0；⇒ **归档与实时源是同一套 5 分钟快照序列**（不是另一套口径）。
    `count_toptrader_*` / `count_long_short_ratio` 与库内三种 `long_short` 在前 5 分槽相对差 ≤2.2e-4
    （量级与 REST 侧 4 位小数舍入一致 ⇒ 同量级同向，但**不是逐位**）。
    ⚠️ `sum_taker_long_short_vol_ratio` 与库内 `taker_ratio.buy_sell_ratio`（REST period=1h）
    **在任何 5 分钟槽上都对不上**（相对差 200%+）—— 因为 REST 的 1h 值是**小时聚合**、
    归档的 5m 值是**5 分钟聚合**，**是两个不同的统计量**（这条直接决定了"不能塞进既有 taker_ratio 表"）。
* fundingRate CSV（3 列）：`calc_time,funding_interval_hours,last_funding_rate`
  （本机实测 2020-01/2026-09 表头一致）
  - `calc_time` = **epoch 毫秒**（实测尾数有 `004/005` ms，**不是整秒**）；
  - `last_funding_rate` = 该次结算的费率（小数，**可为负**，实测 8.482e-05）；
  - **对拍证据**（BTCUSDT 2026-09）：归档 90 行 vs 库内 90 行，
    `calc_time` 取整到秒后**集合完全一致**、费率**最大绝对差 0.000e+00**（逐位相同）
    ⇒ 归档可安全用于「补资金费全史」，且必须**先把毫秒截掉**再与库内对齐（否则会多出一批
    `.005` 秒的"新"行 = 重复记账）。
* 日期覆盖（本机 S3 列举实测，2026-10-15）：
  - BTCUSDT metrics **2020-09-01 → 2026-10-13**（4468 keys = 2234 zip + 2234 CHECKSUM）；
  - ⚠️ **起点按符号不同**：ETHUSDT metrics 实测**起 2021-12-01**（其上市日 2019-11-27）；
    ENAUSDT 起 2024-04-02、0GUSDT 起 2025-09-17（与其上市日同日）
    ⇒ **不能假设"上市日之后就有归档"**，交不到的文件按缺件策略处理（见 `decide_absent`）。
  - BTCUSDT monthly fundingRate **2020-01 → 2026-09**（162 keys）。
  - ⚠️ **最新可用的 daily 文件比"今天"晚 2 天**（2026-10-15 实测：10-14 的文件 404、10-13 的 200）
    —— 与 README 的"次日可用"**不完全一致**（可能只是发布时刻更晚）⇒ `TAIL_LAG_DAYS=2`，
    且窗口尾部 404 一律**不判失败**（记 `partial` 待下轮重试）。
  - ⚠️ 归档目录名脏（`…/metrics/AERGO…` 实测有 `SETTLED` 后缀叠加的历史记载）⇒ 本模块
    **只按符号白名单拼 URL，绝不从列举结果反推符号**。

落表决策（先读现状再定，理由是实测的）
----------------------------------------
1. **metrics → 新表 `metrics_5m`**（不塞既有 `open_interest`/`long_short`/`taker_ratio`）：
   - 粒度不同（归档 5m × 288/日 vs 既有 REST 1h × 24/日）；
   - **归档只给比率、不给分子分母**（无 `long_account`/`short_account`/`buy_vol`/`sell_vol`）
     ⇒ 塞进既有表会让这些列在**绝大多数行**上永久 NULL（既有 C5 判据按它们算一致性，
     静默地在"另一个数据宇宙"上通过）；
   - **taker 是两个不同的统计量**（上面对拍：1h 聚合 vs 5m 聚合，任何槽都对不上）
     ⇒ 同列混装 = 口径静默混装；
   - 体量：525 符号 × 2234 日 × 288 ≈ 3.4 亿行；拆进既有表要变成 5 张表 × 3.4 亿 = 17 亿行、
     且一半列 NULL。
   - 新表**列名与归档逐字一致**（可对拍/可重放），加 `period`（='5m'）与 `source`（='binance-vision'）
     两列做口径与出处标注。下游若要 1h 视图，另派生物化（本模块不做）。
2. **fundingRate → 既有表 `funding`，且只补缺口（anti-join，不覆盖）**：
   - 目标是「补资金费全史」⇒ 直接落进消费方已经在读的那张表；对拍证明两边逐位一致；
   - 归档**没有 `mark_price`**（既有表该列现在 100% 非空）⇒ 补齐行的 `mark_price` 为 NULL，
     这是**已知代价**，写进本注释与报告（消费方若 `avg(mark_price)` 要注意）;
   - **不覆盖**已有行 = 保住 REST 路径的 `mark_price`；重跑幂等（第二遍新增 0 行）；
   - ⚠️ `funding_interval_hours` 在既有表里**没有列**，且**不能给既有表加列**
     （`加密日更.py` 走 `INSERT INTO funding SELECT * FROM _stage_df`，多一列就整轮报错）
     ⇒ 该字段只保留在**原始层**（zip 原样字节）+ 运行日志里。**D3（资金费年化修正）**要用它时，
     从原始层取（本模块不实现 D3）。

写库纪律（全项目硬约束）
--------------------------
* **先落原始层再入库**：`scripts\v2\原始层.py::write('crypto', <日>, '<SYM>.metrics', zip 原样字节)`；
  funding 用 `<SYM>.fundingRate`（按月的文件归到该月 1 日目录）。落盘失败**不阻断取数**但计数上报。
* **写 DuckLake 一律「显式事务 + register + INSERT … SELECT」**，**禁用 `executemany`**
  （实测 4000× 差距 + 静默不落库，见 AGENTS.md 已知陷阱）。
* **写后读回核对行数**（fail-closed）：对不上就抛错、本轮 rc≠0。
* 幂等：metrics 按「日 × 本批符号」DELETE+INSERT（重跑覆盖，接受归档修订）；
  funding 按 anti-join 只插缺的（重跑新增 0 行）。
* 账本 = `import_log`（与 `加密日更.py` 同表同列序、同 status 语义）：
  `dataset='metrics_5m'`（period='5m'，trade_date=UTC 日）·
  `dataset='funding_archive'`（period='1M'，trade_date=该月 1 日）。
  ⚠️ funding 的账本**故意不复用** `dataset='funding'`：那是 REST 路径的口径，
  两边共用一条账本行会互相覆盖（`加密日更.py` 会按它自己的账本重取并 DELETE 区间）。

用法
======
    %PY% scripts\v2\落地\加密归档源.py --dry-run                    # 只报计划，不联网不写库
    %PY% scripts\v2\落地\加密归档源.py                              # 增量：metrics 近 7 天 + funding 近 2 个完整月
    %PY% scripts\v2\落地\加密归档源.py --datasets metrics --symbols "BTCUSDT,ETHUSDT" --start 2026-10-01
    %PY% scripts\v2\落地\加密归档源.py --datasets metrics --symbols all --start 2025-01-01 --limit 200
    %PY% scripts\v2\落地\加密归档源.py --datasets funding --symbols all --start 2020-01 --end 2021-12
    %PY% scripts\v2\落地\加密归档源.py --self-test                  # 判据自证（不联网不连库）
    %PY% scripts\v2\落地\加密归档源.py --source-check --sample 10  # **D2**：账本 ↔ S3 归档清单对拍（只列举，不下载）
    %PY% scripts\v2\落地\加密归档源.py --json                       # 机器接口（envelope schema=1）

    ⚠️ `--limit N` = **每个数据集各限 N 个文件**（不是全局），否则前一个数据集会把额度吃光、
       后一个**一个都不跑**且看起来正常结束（本仓刚踩过同形的"头部队饿死后队"）。
    ⚠️ `--source-check` 是**独立模式**（不下载、不写库、不写原始层；只读挂库 + 逐符号 S3 列举）：
       每个(dataset, 符号) 1 次 HTTP ⇒ `--sample N` 控制抽检规模。判红两类：
       「归档有 / 我们无账本」（覆盖缺口）与「账本 ok / 归档没有」（🔴 账本在撒谎）。

⚠️ **逗号列表一律加引号**（PowerShell 会把 `1d`/`1l` 当数值字面量后缀，本仓已踩过）。
⚠️ 网络：加密源**必须显式走代理**，只认 `ADATA_CRYPTO_PROXY`（缺省 `http://127.0.0.1:7897`；
     `direct` = 强制直连）。HTTP 一律复用 `_cryptosrc.HttpClient`
    （同 Session / 同代理解析 / 同 `CryptoBudgetError` 预算纪律），**不另造一套 HTTP**。
⚠️ 规模（实测推算，别一键全量）：daily metrics 是**一符号一日一个文件**，
     全量回补 = 525 符号 × 2234 日 ≈ **117 万个文件**（归档**没有** metrics 的 monthly 汇总）
     ⇒ 生产用法是**按日增量**（≈525 文件/日 ≈ 5~6 分钟），历史回补请用 `--limit` 分批 / 只挑标的。
"""
from __future__ import annotations

import io
import json
import os
import re
import sys
import time
import zipfile
import xml.etree.ElementTree as _ET
from datetime import date as _date, datetime, timedelta, timezone
from typing import Any, Callable, Iterable
from urllib.parse import quote as _quote

# ⚠️ 与项目其他数据源**相反**：加密交易所直连不通（DNS 污染 + 超时），必须走 Clash 代理。
# 这里清掉通用代理变量只是防"半路被别的脚本设上"，真正的代理由 `_cryptosrc.resolve_proxy()`
# **显式**注入（只认 ADATA_CRYPTO_PROXY）。
for _k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
    os.environ.pop(_k, None)

from pathlib import Path  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))          # scripts\v2
from lakedb import lake_attach, notify_backup                            # noqa: E402
import _cryptosrc as CS                                                  # noqa: E402

# CLI 参数白名单（未知旗标 fail fast，不静默忽略 —— CLI 接口规范 §2）
_KNOWN_FLAGS = (
    "--dry-run", "--json", "--help", "--self-test",
    "--symbols", "--datasets", "--start", "--end",
    "--budget", "--pause", "--limit",
    "--source-check", "--sample", "--compare-symbols",
)

CMD = "加密归档源"

#: 归档基址（data.binance.vision 由 S3 直供；U 本位合约 = futures/um）
ARCHIVE_BASE = "https://data.binance.vision/data/futures/um"
#: S3 列举入口（免鉴权；D2 的「账本 ↔ 归档清单」对拍走它，主流程按符号白名单拼 URL）
S3_LIST = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
#: S3 ListObjectsV2 响应的 XML 命名空间（`Contents`/`CommonPrefixes`/`NextContinuationToken`）
_S3_KV = "{http://s3.amazonaws.com/doc/2006-03-01/}"
#: S3 每页上限（实测 1000；**不翻页会静默截断** ⇒ 见 `s3_list_prefix` 的红字）
S3_PAGE_ITEMS = 1000
#: D2 数据集 → S3 前缀段（daily metrics / monthly fundingRate）
ARCHIVE_SET = {
    "metrics": ("daily", "metrics"),
    "funding": ("monthly", "fundingRate"),
}


def _set_name(dataset: str) -> str:
    """数据集的**归档目录名**（`metrics` / `fundingRate`）。

    抽成函数不是为了好看：`--source-check` 的前缀与 `parse_archive_keys` 的**文件名模式**
    必须来自同一个源，否则"列举前缀改了、解析模式没改"会让每个 key 都变成 extra。
    **测试与红例证明靠替换本函数来注入坏前缀**（比替换整个 dict 更小、更精确）。
    """
    return ARCHIVE_SET[dataset][1]


#: metrics 归档 CSV 的列（**按列名取值，不按位置** —— 位置解析在源加列时会静默错位）
METRICS_SRC = ("create_time", "symbol", "sum_open_interest", "sum_open_interest_value",
               "count_toptrader_long_short_ratio", "sum_toptrader_long_short_ratio",
               "count_long_short_ratio", "sum_taker_long_short_vol_ratio")
#: fundingRate 归档 CSV 的列（同上，按列名）
FUNDING_SRC = ("calc_time", "funding_interval_hours", "last_funding_rate")

#: 落表列（顺序必须与 DDL 一致 —— `INSERT INTO t SELECT * FROM df` 按列序）
METRICS_COLS = ("symbol", "period", "ts", "sum_open_interest", "sum_open_interest_value",
                "count_toptrader_long_short_ratio", "sum_toptrader_long_short_ratio",
                "count_long_short_ratio", "sum_taker_long_short_vol_ratio", "source")
FUNDING_COLS = ("symbol", "funding_time", "funding_rate", "mark_price", "source")
#: `import_log` 列序（与 `加密日更.py` 的 `COLS["import_log"]` 逐字一致 —— 口径不许分裂）
IMPORT_LOG_COLS = ("dataset", "symbol", "freq", "period", "kind", "trade_date",
                   "rows", "status", "elapsed_ms", "created_at")

METRICS_PERIOD = "5m"
SOURCE_METRICS = "binance-vision"
SOURCE_FUNDING = "binance-vision"

#: 账本 dataset 名（**故意与 REST 路径分开**，见模块头「写库纪律」）
DATASET_METRICS = "metrics_5m"
DATASET_FUNDING = "funding_archive"

#: 归档物理起点（本机列举实测）：metrics 最早 2020-09-01、fundingRate 最早 2020-01。
#: ⚠️ 实测**逐符号不同**（ETHUSDT metrics 起 2021-12-01）⇒ 这两个常量只用来**夹窗口下界**，
#: 不能用它推断"某符号该有文件"。
METRICS_FLOOR = _date(2020, 9, 1)
FUNDING_FLOOR = _date(2020, 1, 1)

#: daily 文件的发布滞后（本机实测 2026-10-15 时 10-14 仍 404、10-13 可用）。
#: 窗口上界 = 今天 − TAIL_LAG_DAYS；**尾部 404 记 partial（下轮重试）而不是失败**。
TAIL_LAG_DAYS = 2
#: 404 且早于 `今天 − ABSENT_OLD_DAYS` ⇒ 判「源侧确实没有」（记 ok/0，不再重试，与
#: `加密日更.py` 的 kline「整段早于上市日 ⇒ 记 ok」同口径）；否则记 partial（可能只是尚未发布）。
ABSENT_OLD_DAYS = 30

DEFAULT_BUDGET_S = 900.0
#: 缺省增量窗口：metrics 取近 7 个 UTC 日（覆盖机械任务停摆后的追赶），funding 取近 2 个完整月。
DEFAULT_METRICS_DAYS = 7
DEFAULT_FUNDING_MONTHS = 2

ALL_DATASETS = ("metrics", "funding")

MAX_SYMBOL_LEN = 30
_SYMBOL_RE = re.compile(r"^[A-Z0-9_]{2,%d}$" % MAX_SYMBOL_LEN)
_MONTH_RE = re.compile(r"^(\d{4})-(\d{1,2})$")
_DAY_RE = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})$")

JSON_MODE = False
VERIFY = True
_t0 = time.time()


# ---------------------------------------------------------------- 基础设施

# ── 统一日志（与全仓一致）：人读照旧走 stderr，同一条落盘 logs\。
import os as _os_log, sys as _sys_log                                # noqa: E402
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup                                  # noqa: E402
_LOG = _日志setup(CMD)


def log(msg: str) -> None:
    """人读日志 → **stderr**（envelope 恒走 stdout）；时间戳用 **UTC**（加密域口径）。"""
    print(f"[{_utcnow():%H:%M:%S}] {msg}", file=sys.stderr, flush=True)
    _LOG.info(msg, quiet=True)


def emit_json(ok: bool, data=None, code: str = "", msg: str = "") -> None:
    """机器接口：`--json` 时末尾输出 envelope schema=1（stdout；**不加** ensure_ascii）。"""
    if not JSON_MODE:
        return
    env = {"schema": 1, "ok": ok, "command": CMD}
    env["data" if ok else "error"] = data if ok else {"code": code, "message": msg}
    print(json.dumps(env, default=str), flush=True)


def _utcnow() -> datetime:
    """UTC naive "现在"（全模块口径：UTC naive，与库内 ts 一致）。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class ArchiveParseError(CS.CryptoSourceError):
    """归档文件**格式/取值不合法**（畸形 CSV、缺列、0 行、自相矛盾）。

    继承 `CryptoSourceError` ⇒ 调用方原有的 `except CryptoSourceError` 行为不变（不会被静默放行）。
    """


class ArchiveMissing(CS.CryptoSourceError):
    """归档**没有这个文件**（HTTP 404）—— 源侧事实，不是"取数失败"（见 `decide_absent`）。"""


# ---------------------------------------------------------------- 命名与解析（纯函数）

def norm_symbol(sym: str) -> str:
    """符号规范化：去空白 + **大写** + 白名单字符校验（防路径穿越/脏目录名）。

    实测归档目录名有脏的（`AERGOUSDTSETTLED` 这类后缀叠加）⇒ **符号一律来自本库白名单**，
    绝不从列举结果反推。大小写：URL 与文件名都用下标原文（Binance 全大写），
    所以这里把 `btcusdt` 也接住（归一成 `BTCUSDT`）。
    """
    s = str(sym).strip().upper()
    if not _SYMBOL_RE.match(s):
        raise ValueError(f"非法符号 {sym!r}（只允许 A-Z0-9_，长度 2~{MAX_SYMBOL_LEN}）")
    return s


def partition_symbols(symbols: list) -> tuple[list, list]:
    """把符号表切成 `(可请求, 名字不符白名单)` 两堆（**纯函数**）。

    🔴 为什么必须有（2026-10-15 实测发现）：`symbol_meta` 里有 **CJK 命名的 meme 永续**
    （实测 `我踏马来了USDT` / `牛来USDT` / `龙虾USDT` —— 归档目录里**确实有**它们的目录），
    而本模块把符号拼进 URL 与原始层文件名 ⇒ 首版会在 `norm_symbol` 抛 `ValueError`
    **打崩整轮**（未捕获）。现在改为：**可请求的照常跑，不符的显式上报并跳过**
    （不是静默跳过：计 `skipped_symbols` + 日志点名 + `--json` 带出），要接它们得先建
    符号映射/编码规则（D4 标的池修正的活，**不在 D1 范围**）。
    """
    good, bad = [], []
    for s in symbols:
        try:
            good.append(norm_symbol(s))
        except ValueError:
            bad.append(str(s))
    return good, bad


def parse_day(s) -> _date:
    """`YYYY-MM-DD` / `YYYY-M-D` / `YYYYMMDD` → date（严格校验，不做静默纠正）。"""
    if isinstance(s, datetime):
        return s.date()
    if isinstance(s, _date):
        return s
    t = str(s).strip().replace("/", "-")
    m = _DAY_RE.match(t)
    if not m and len(t) == 8 and t.isdigit():
        m = _DAY_RE.match(f"{t[:4]}-{t[4:6]}-{t[6:8]}")
    if not m:
        raise ValueError(f"日期格式应为 YYYY-MM-DD 或 YYYYMMDD，收到 {s!r}")
    y, mo, d = (int(x) for x in m.groups())
    return _date(y, mo, d)


def parse_month(s) -> _date:
    """`YYYY-MM` → 该月 1 日（**月份补零**：`2026-1` 与 `2026-01` 等价）。"""
    if isinstance(s, _date):
        return _date(s.year, s.month, 1)
    m = _MONTH_RE.match(str(s).strip())
    if not m:
        raise ValueError(f"月份格式应为 YYYY-MM，收到 {s!r}")
    y, mo = int(m.group(1)), int(m.group(2))
    if not 1 <= mo <= 12:
        raise ValueError(f"月份越界：{s!r}")
    return _date(y, mo, 1)


def month_end(m: _date) -> _date:
    """该月最后一日的**次日**（半开区间上界）。"""
    m = _date(m.year, m.month, 1)
    return _date(m.year + (m.month == 12), (m.month % 12) + 1, 1)


def month_of(value) -> _date:
    """`YYYY-MM` **或** `YYYY-MM-DD` → 该月 1 日。

    🔴 为什么两种都接（2026-10-15 实测踩到）：`--start` 是**一个**参数、metrics 要日、
    funding 要月 ⇒ 用户自然会写 `--start 2026-10-01`；首版在 funding 侧直接 `parse_month('2026-10-01')`
    就 **bad_args rc=2 整条命令跑不起来**（"月份格式应为 YYYY-MM"）。月从日里取即可，没有歧义。
    """
    try:
        return parse_month(value)
    except ValueError:
        return parse_month(parse_day(value))


def months_back(m: _date, n: int) -> _date:
    """往前推 `n` 个月（n≥0；用于"近 N 个完整月"的缺省窗口）。"""
    cur = parse_month(m)
    for _ in range(max(0, int(n))):
        cur = parse_month(cur - timedelta(days=1))
    return cur


def metrics_zip_name(sym: str, day: _date) -> str:
    """`BTCUSDT-metrics-2026-10-13.zip`（**日期零填充**）。"""
    return f"{norm_symbol(sym)}-metrics-{parse_day(day):%Y-%m-%d}.zip"


def metrics_csv_name(sym: str, day: _date) -> str:
    """zip **内层**成员名 = `<SYM>-metrics-<YYYY-MM-DD>.csv`（实测；与 zip 名只差扩展名）。

    ⚠️ 别把 zip 名当成员名（首版就这么错过：`expect_name` 传 `.zip` ⇒ 每个文件都被"成员名不符"拒掉）。
    """
    return f"{norm_symbol(sym)}-metrics-{parse_day(day):%Y-%m-%d}.csv"


def metrics_url(sym: str, day: _date) -> str:
    """`…/futures/um/daily/metrics/<SYM>/<SYM>-metrics-<YYYY-MM-DD>.zip`。"""
    s = norm_symbol(sym)
    return f"{ARCHIVE_BASE}/daily/metrics/{s}/{metrics_zip_name(s, day)}"


def funding_zip_name(sym: str, month: _date) -> str:
    """`BTCUSDT-fundingRate-2026-09.zip`（**月份零填充**）。"""
    m = parse_month(month)
    return f"{norm_symbol(sym)}-fundingRate-{m:%Y-%m}.zip"


def funding_csv_name(sym: str, month: _date) -> str:
    """zip **内层**成员名 = `<SYM>-fundingRate-<YYYY-MM>.csv`（实测）。"""
    m = parse_month(month)
    return f"{norm_symbol(sym)}-fundingRate-{m:%Y-%m}.csv"


def funding_url(sym: str, month: _date) -> str:
    """`…/futures/um/monthly/fundingRate/<SYM>/<SYM>-fundingRate-<YYYY-MM>.zip`。"""
    s = norm_symbol(sym)
    return f"{ARCHIVE_BASE}/monthly/fundingRate/{s}/{funding_zip_name(s, month)}"


def read_zip_csv(payload: bytes, *, expect_name: str = "") -> tuple[str, str]:
    """从 zip 里取出**唯一**一个 CSV → `(成员名, 文本)`。

    🔴 `zipfile.ZipFile.read()` 会**校验 zip 内 CRC32**（不匹配抛 `BadZipFile`）⇒ 传输截断
    这类损坏在解析前就被抓住了（免费的完整性门）；`.CHECKSUM`（sha256）留给需要时的额外核对
    （每文件多一次请求 ⇒ 不在批量路径默认开）。
    """
    try:
        zf = zipfile.ZipFile(io.BytesIO(payload))
        names = [n for n in zf.namelist() if not n.endswith("/")]
        if len(names) != 1:
            raise ArchiveParseError(f"zip 内应恰有 1 个成员，实得 {names}")
        raw = zf.read(names[0])
    except ArchiveParseError:
        raise
    except Exception as e:                                                # noqa: BLE001
        raise ArchiveParseError(f"zip 解析失败（{type(e).__name__}: {e}）") from e
    if expect_name and names[0] != expect_name:
        raise ArchiveParseError(f"zip 成员名不符：期望 {expect_name}、实得 {names[0]}")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        raise ArchiveParseError(f"zip 内文本不是 UTF-8：{e}") from e
    return names[0], text


def _csv_table(text: str) -> tuple[list[str], list[list[str]]]:
    """极简 CSV → `(表头, 数据行)`（去空行；归档 CSV 无引号/逗号转义，实测确认）。"""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        raise ArchiveParseError("CSV 为空")
    hdr = [c.strip() for c in lines[0].split(",")]
    rows = [[c.strip() for c in ln.split(",")] for ln in lines[1:]]
    return hdr, rows


def _require_cols(hdr: list[str], want: Iterable[str], what: str) -> dict:
    """按列名建索引；缺列即拒（**不按位置解析**：源加列时会静默错位）。"""
    idx = {c: i for i, c in enumerate(hdr)}
    missing = [c for c in want if c not in idx]
    if missing:
        raise ArchiveParseError(f"{what} 缺列 {missing}（表头 {hdr}）—— 拒绝入库")
    return idx


def _fnum(s: str, col: str, *, negative_ok: bool = False, allow_empty: bool = False):
    """字符串 → float（严格：非数/非有限数/（可选）负数一律拒）。

    🔴 **`allow_empty`（默认 False）**：`True` 时**空字符串/纯空白 ⇒ None（NULL）**，
    其余判据**一条不减**。为什么必须区分（2026-10-15 实测 + 老板当场批准）：
      归档 `metrics` 里**确实有空数值** —— 实测 5 个符号的 `2026-10-13` 有比率列是 `''`
      （`1000000BOBUSDT` / `BASUSDT` / `PROMPTUSDT` / `PUMPBTCUSDT` / `TOSHIUSDT`）。
      原实现把空串当"不是数" ⇒ **整份 zip 判 `解析拒绝入库`**：① 同一份文件里**其他列**
      （持仓量/主动买卖）也一起丢；② 每小时重下重判、**永远 fail**（c3 载体每轮都报这几条）。
      比率列（top-trader / taker 那几个）本来就允许缺 —— 交易所对流动性差的合约就是不给，
      把它记成 NULL 是**如实**，不是"放过坏数据"。
    ⚠️ 放宽的**只到"空"这一格**：非空但非数（`abcd`）、`NaN`/`inf`、负值仍全部拒
    （`--self-test` 有专门的反例钉死这一点）。
    """
    if allow_empty and (s is None or str(s).strip() == ""):
        return None
    try:
        v = float(s)
    except (TypeError, ValueError) as e:
        raise ArchiveParseError(f"列 {col} 不是数：{s!r}") from e
    if v != v or v in (float("inf"), float("-inf")):
        raise ArchiveParseError(f"列 {col} 不是有限数：{s!r}")
    if v < 0 and not negative_ok:
        raise ArchiveParseError(f"列 {col} 为负数（{v}）—— 拒绝入库")
    return v


def _dedupe(rows: list[tuple], key_idx: int, what: str) -> tuple[list[tuple], int]:
    """按 `key_idx` 去重：**完全相同的行**静默去重并计数；**键同值不同** ⇒ 拒（自相矛盾）。

    🔴 为什么必须有：**实测** `BTCUSDT-metrics-2020-09-01.zip` 576 行 = 288 唯一时刻
    **每行原样重复一次**（相邻重复对 288）。不去重就等于把当天数据翻倍写进库，
    而"唯一键"是本仓时序表的硬要求（`加密质检` C2 就是查这个）。
    """
    seen: dict[Any, tuple] = {}
    dup = 0
    for r in rows:
        k = r[key_idx]
        if k in seen:
            if seen[k] == r:
                dup += 1
                continue
            raise ArchiveParseError(
                f"{what} 同一键 {k!r} 出现两条**不同**的记录（{seen[k]} vs {r}）—— 拒绝入库")
        seen[k] = r
    return list(seen.values()), dup


def parse_metrics_csv(text: str, *, symbol: str, day: _date) -> tuple[list[tuple], int]:
    """归档 metrics CSV → `METRICS_COLS` 形状的行列表 + 去重条数。

    判据（每条都对应一类真实畸形，负例见 `--self-test`）：
      ① 缺列/表头不符 ⇒ 拒；② `symbol` 列必须等于请求的符号；③ `create_time` 必须是
      **该日的** `YYYY-MM-DD HH:MM:SS`（不是则说明取错了文件）；④ 数值必须有限、
      持仓量/持仓额/比率**不许为负**（比率为正数定义）；⑤ 全同重复行去重、同键不同值拒；
      ⑥ **0 数据行 ⇒ 拒**（"解析出 0 行"绝不能当成成功）。
    """
    sym = norm_symbol(symbol)
    d = parse_day(day)
    hdr, rows = _csv_table(text)
    idx = _require_cols(hdr, METRICS_SRC, "metrics")
    if not rows:
        raise ArchiveParseError("metrics CSV 只有表头、0 数据行 —— 判异常（不当作成功）")
    out: list[tuple] = []
    for r in rows:
        if len(r) != len(hdr):
            raise ArchiveParseError(f"列数不符：表头 {len(hdr)} 列、数据 {len(r)} 列（{r[:3]}…）")
        rsym = r[idx["symbol"]].upper()
        if rsym != sym:
            raise ArchiveParseError(f"第 {idx['symbol']} 列符号 {rsym!r} ≠ 请求符号 {sym!r}")
        try:
            ts = datetime.strptime(r[idx["create_time"]], "%Y-%m-%d %H:%M:%S")
        except ValueError as e:
            raise ArchiveParseError(f"create_time 格式不是 '%Y-%m-%d %H:%M:%S'：{r[idx['create_time']]!r}") from e
        if ts.date() != d:
            raise ArchiveParseError(f"create_time {ts} 不属于请求日 {d} —— 文件与请求不匹配")
        out.append((
            sym, METRICS_PERIOD, ts,
            # ⚠️ 比率四列允许**空**（⇒ NULL，实测确有，见 _fnum 注释）；持仓量/持仓额两列**不许空**
            #    （它们是该数据集的主体，空了说明文件不对）⇒ allow_empty 只给比率列。
            _fnum(r[idx["sum_open_interest"]], "sum_open_interest"),
            _fnum(r[idx["sum_open_interest_value"]], "sum_open_interest_value"),
            _fnum(r[idx["count_toptrader_long_short_ratio"]], "count_toptrader_long_short_ratio",
                  negative_ok=False, allow_empty=True),
            _fnum(r[idx["sum_toptrader_long_short_ratio"]], "sum_toptrader_long_short_ratio",
                  negative_ok=False, allow_empty=True),
            _fnum(r[idx["count_long_short_ratio"]], "count_long_short_ratio",
                  negative_ok=False, allow_empty=True),
            _fnum(r[idx["sum_taker_long_short_vol_ratio"]], "sum_taker_long_short_vol_ratio",
                  negative_ok=False, allow_empty=True),
            SOURCE_METRICS,
        ))
    uniq, dup = _dedupe(out, 2, "metrics")
    if not uniq:
        raise ArchiveParseError("metrics 去重后 0 行 —— 判异常")
    return uniq, dup


def parse_funding_csv(text: str, *, symbol: str, month: _date) -> tuple[list[tuple], int, set]:
    """归档 fundingRate CSV → `FUNDING_COLS` 形状（`mark_price` = None）+ 去重条数 + 间隔集合。

    ⚠️ **费率可以为负**（资金费本来就有正有负）⇒ 与 metrics 不同，这里不做非负校验；
    校验的是：`calc_time` 是**毫秒**量级（1e12~4e12，防"秒/毫秒"单位静默切换产生 1970 年）、
    `funding_interval_hours` 为正整数、`last_funding_rate` 是有限数、时间落在该月内。
    """
    sym = norm_symbol(symbol)
    m0 = parse_month(month)
    m1 = month_end(m0)
    hdr, rows = _csv_table(text)
    idx = _require_cols(hdr, FUNDING_SRC, "fundingRate")
    if not rows:
        raise ArchiveParseError("fundingRate CSV 只有表头、0 数据行 —— 判异常（不当作成功）")
    out: list[tuple] = []
    intervals: set = set()
    for r in rows:
        if len(r) != len(hdr):
            raise ArchiveParseError(f"列数不符：表头 {len(hdr)}、数据 {len(r)}（{r[:3]}…）")
        raw_ms = r[idx["calc_time"]]
        if not raw_ms.isdigit():
            raise ArchiveParseError(f"calc_time 不是整数毫秒：{raw_ms!r}")
        ms = int(raw_ms)
        if not (10 ** 12 <= ms <= 4 * 10 ** 12):
            raise ArchiveParseError(
                f"calc_time {ms} 不在毫秒量级（1e12~4e12）—— 疑似单位变了（秒/微秒），拒绝入库")
        # 🔴 **必须截断到秒**：实测归档毫秒尾数有 1/4/5ms，而库内 REST 行是整秒
        # ⇒ 不截断就会与既有行错开、造出重复的"新"结算点（对拍实测：截断后集合完全一致）。
        ts = datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).replace(tzinfo=None, microsecond=0)
        if not (m0 <= ts.date() < m1):
            raise ArchiveParseError(f"calc_time {ts} 不在 {m0:%Y-%m} 内 —— 文件与请求不匹配")
        iv = r[idx["funding_interval_hours"]]
        if not iv.isdigit() or int(iv) <= 0:
            raise ArchiveParseError(f"funding_interval_hours 非法：{iv!r}")
        intervals.add(int(iv))
        out.append((sym, ts, _fnum(r[idx["last_funding_rate"]], "last_funding_rate",
                                   negative_ok=True), None, SOURCE_FUNDING))
    uniq, dup = _dedupe(out, 1, "fundingRate")
    if not uniq:
        raise ArchiveParseError("fundingRate 去重后 0 行 —— 判异常")
    return uniq, dup, intervals


# ---------------------------------------------------------------- 计划（纯函数，自检主对象）

def take_files_left(unit_syms: list, left) -> tuple[list, int]:
    """`--limit` 的切片（**纯函数**）：`(本轮要做的符号, 剩余额度)`。

    `left is None` ⇒ 不限（原样返回）；`left <= 0` ⇒ 一个都不做（返回空 + 0）。
    ⚠️ 额度**每个数据集各算一份**（见 main 里的注释与模块头用法）：全局共享会让前一个
    数据集把额度吃光、后一个**一个都不跑**却看起来正常结束（同形的"头部队饿死后队"本仓刚踩过）。
    """
    if left is None:
        return list(unit_syms), None
    if left <= 0:
        return [], 0
    return list(unit_syms[:left]), int(left)


def days_desc(lo: _date, hi: _date) -> list[_date]:
    """`[lo, hi]` 内的日期**倒序**（新→旧；预算被切断时先保住最新那段）。"""
    out, cur = [], hi
    while cur >= lo:
        out.append(cur)
        cur -= timedelta(days=1)
    return out


def months_desc(lo: _date, hi: _date) -> list[_date]:
    """`[lo, hi]` 内的月份（各月 1 日）倒序。"""
    out, cur = [], parse_month(hi)
    lo_m = parse_month(lo)
    while cur >= lo_m:
        out.append(cur)
        cur = _date(cur.year - (cur.month == 1), 12 if cur.month == 1 else cur.month - 1, 1)
    return out


def plan_days(start: _date, end: _date, onboard, done: set, today: _date,
              floor: _date = METRICS_FLOOR) -> list[_date]:
    """**单个符号**待跑的 UTC 日（倒序）。

    夹取三层下界：`start` · `floor`（归档物理起点）· `onboard`（该符号上市日，None = 不夹）；
    上界 = `min(end, today − TAIL_LAG_DAYS)`（归档尚未发布的日**根本不请求**，不制造 404 噪音）；
    再减去 `done`（账本里 `status='ok'` 的日子 ⇒ **幂等跳过**）。
    """
    last = min(parse_day(end), today - timedelta(days=TAIL_LAG_DAYS))
    lo = max(parse_day(start), parse_day(floor))
    if onboard is not None:
        ob = onboard.date() if isinstance(onboard, datetime) else parse_day(onboard)
        lo = max(lo, ob)
    if last < lo:
        return []
    return [d for d in days_desc(lo, last) if d not in done]


def plan_months(start: _date, end: _date, onboard, done: set, today: _date,
                floor: _date = FUNDING_FLOOR) -> list[_date]:
    """**单个符号**待跑的月份（倒序）。

    上界再夹一层「**只跑已完整的月**」：月度文件在**下个月第一个周一**才发布
    ⇒ 该月未走完/刚走完的月份**不请求**（`today` 所在月一律排除）。
    """
    this_month = _date(today.year, today.month, 1)
    last = min(parse_month(end), this_month - timedelta(days=1))
    lo = max(parse_month(start), parse_month(floor))
    if onboard is not None:
        ob = onboard.date() if isinstance(onboard, datetime) else parse_day(onboard)
        lo = max(lo, _date(ob.year, ob.month, 1))
    if last < lo:
        return []
    return [m for m in months_desc(lo, last) if m not in done]


def decide_absent(day: _date, today: _date, *, old_days: int = ABSENT_OLD_DAYS) -> tuple[str, str]:
    """**404（归档没有这个文件）** 的处置 → `(status, reason)`。

    - 早于 `today − old_days` ⇒ `('ok', 'absent_source')`：
      源侧确实没有（实测 ETHUSDT metrics 起 2021-12-01，而其上市日 2019-11-27）
      ⇒ 记账 ok/0 = "已查过、源侧没有、不必重取"（与 `加密日更.py` kline 的 pre-onboard 口径一致）。
    - 否则 ⇒ `('partial', 'absent_recent')`：可能只是**尚未发布**（实测 daily 滞后 2 天，
      也可能更晚）⇒ 记 partial（**下轮重试**、不计失败、不冻结）。
    """
    d = parse_day(day)
    if d < today - timedelta(days=old_days):
        return "ok", "absent_source"
    return "partial", "absent_recent"


def classify_error(ex: BaseException) -> str:
    """异常归类：`defer`（预算切在这中间，本轮没真跑）/ `missing`（404）/ `fail`（其余一切）。

    ⚠️ 只按**类型**判，不许按消息文本（文案一改就静默把真失败当"未跑"，本仓踩过）。
    """
    if isinstance(ex, CS.CryptoBudgetError):
        return "defer"
    if isinstance(ex, ArchiveMissing):
        return "missing"
    return "fail"


# ---------------------------------------------------------------- HTTP（复用 HttpClient）

def fetch_bytes(http, url: str, *, label: str = "") -> bytes:
    """GET **原始字节**（zip / XML），复用 `_cryptosrc.HttpClient` 的 Session 与预算纪律。

    为什么复用 `http._s`（同一个 `requests.Session`）而不是自建 Session：
      - 代理解析（只认 `ADATA_CRYPTO_PROXY`）、`trust_env=False`、UA 三处**必须**与
        `加密日更.py` 完全一致 —— 自建一套就是"另造一套 HTTP"（工单明令禁止），
        且任何一处走样都会表现为"本机连不上归档"的假故障；
      - 预算/重试语义照抄 `get_json`：超预算抛 `CryptoBudgetError`（**不是** fail），
        瞬态错误有界重试，**404 不重试**（确定性错误，重试只烧预算）。
    """
    import requests
    retry = int(http.retry)
    for attempt in range(retry + 1):
        if http.left() <= 0:
            raise CS.CryptoBudgetError(
                f"取数超预算（{http.budget_s:.0f}s）：{label or url}")
        http.calls += 1
        try:
            r = http._s.get(url, timeout=http.timeout)
            if r.status_code == 200:
                return r.content
            if r.status_code == 404:
                raise ArchiveMissing(f"归档无此文件（HTTP 404）：{label or url}")
            if r.status_code in (429, 500, 502, 503, 504):
                last = CS.CryptoSourceError(f"HTTP {r.status_code}")
            else:
                raise CS.CryptoSourceError(f"{label or url} 返回 HTTP {r.status_code}")
        except (ArchiveMissing, CS.CryptoSourceError):
            raise
        except requests.RequestException as e:            # 连接/超时 → 瞬态
            last = e
        if attempt < retry:
            time.sleep(min(http.backoff[attempt], max(0.0, http.left())))
    raise CS.CryptoSourceError(f"{label or url} 重试 {retry} 次仍失败：{last}")


def _raw_write(day: str, ident: str, payload: bytes, url: str) -> str:
    """落原始层（**源原样字节**）；返回 '' / 'ok' / 'skipped' / 'error'。"""
    try:
        import 原始层 as _R
        res = _R.write(CS.RAW_DOMAIN, day, ident, payload, url=url, note="zip-bytes")
        if res.get("error"):
            return "error"
        if res.get("skipped"):
            return "skipped"
        return "ok"
    except Exception as e:                                                # noqa: BLE001
        log(f"  ⚠️ 原始层写失败（{type(e).__name__}: {e}）—— 已继续取数")
        return "error"


# ---------------------------------------------------------------- 库

METRICS_DDL = """
CREATE TABLE IF NOT EXISTS metrics_5m (
    symbol VARCHAR, period VARCHAR, ts TIMESTAMP,
    sum_open_interest DOUBLE, sum_open_interest_value DOUBLE,
    count_toptrader_long_short_ratio DOUBLE, sum_toptrader_long_short_ratio DOUBLE,
    count_long_short_ratio DOUBLE, sum_taker_long_short_vol_ratio DOUBLE,
    source VARCHAR
)
"""

FUNDING_DDL = """
CREATE TABLE IF NOT EXISTS funding (
    symbol VARCHAR, funding_time TIMESTAMP,
    funding_rate DOUBLE, mark_price DOUBLE, source VARCHAR
)
"""

IMPORT_LOG_DDL = """
CREATE TABLE IF NOT EXISTS import_log (
    dataset VARCHAR, symbol VARCHAR, freq VARCHAR, period VARCHAR, kind VARCHAR,
    trade_date DATE, rows BIGINT, status VARCHAR, elapsed_ms BIGINT,
    created_at TIMESTAMP
)
"""


def connect_db(*, read_only: bool = True, create: bool = False):
    """挂 ducklake_crypto（写方 `ro=False` + USE，无前缀 DDL 落该库）。"""
    import duckdb
    con = duckdb.connect()
    con.execute("SET threads=4")
    con.execute("SET memory_limit='4GB'")           # 本机 31.9GB，脚本取 4GB 级（硬约束 8）
    con.execute("SET temp_directory='E:/A-data/_tmp/duck_spill'")
    con.execute("SET autoinstall_known_extensions=false")
    con.execute("SET autoload_known_extensions=false")
    # ⚠️ `use=True` 必须显式给：`lake_attach` 的缺省是 `use = not ro`
    # ⇒ **只读挂载不会 USE**，无前缀 SQL 会打到内存库，报
    # `Catalog Error: Table with name import_log does not exist`（2026-10-15 dry-run 实测踩到）。
    lake_attach(con, "crypto", ro=read_only, create=create, use=True)
    return con


def ensure_schema(con) -> None:
    """建表（幂等；DuckLake 不支持 PK/UNIQUE ⇒ 唯一性全在应用层）。"""
    for stmt in (METRICS_DDL, FUNDING_DDL, IMPORT_LOG_DDL):
        con.execute(stmt.strip())


def logged_keys(con, dataset: str, lo: _date, hi: _date, *, period: str) -> set:
    """`(symbol, 单元起点)` 形式的**已完成**集合（`status='ok'`）——幂等跳过的唯一判据。

    ⚠️ **只认 `ok`**：`partial`（含"归档尚未发布"）与 `fail` 都不算完成，下轮要重做
    —— 与 `加密日更.py::logged_days` 同口径。
    ⚠️ 这里**不设** `created_at >= trade_date + 1 天` 那道读取侧守门：归档文件是**整天/整月**产物，
    能下到就是完整的（当日的 REST 快照才会不完整，那是另一条路径的问题）。
    """
    rows = con.execute(
        "SELECT symbol, trade_date FROM import_log WHERE dataset=? AND period=? AND status='ok' "
        "AND trade_date >= ? AND trade_date <= ?", [dataset, period, lo, hi]).fetchall()
    return {(r[0], r[1]) for r in rows}


def _rollback(con) -> None:
    """尽力回滚；**回滚本身失败不许盖掉原始异常**。

    🔴 2026-10-15 实测：DuckLake 里写事务因 catalog 被占（`database is locked`）失败时，
    事务可能已被引擎撤销 ⇒ 再 `con.execute("ROLLBACK")` 抛
    `TransactionException: cannot rollback - no transaction is active`，
    **把"库被锁"这条真因盖成一句误导人的回滚错误**（排查时最怕这个）。
    """
    try:
        con.execute("ROLLBACK")
    except Exception:                                                     # noqa: BLE001
        pass


def mark_units(con, dataset: str, period: str, unit: _date, marks: list,
               elapsed_ms: int) -> None:
    """批量写 `import_log`（**一个单元 = 一次事务**；`marks = [(symbol, rows, status), …]`）。

    🔴 批量的理由与 `加密日更.py::mark_many` 完全一致：逐行写是 DuckLake 黑洞
    （实测 2589 天 × 2 语句 = 3.2 分钟/标的）。这里一个 UTC 日/一个月只写一次事务。
    🔴 **不用 `INSERT OR IGNORE`**（DuckLake 里静默退化为普通 INSERT）⇒ 先 DELETE 再 INSERT。
    """
    import pandas as pd
    if not marks:
        return
    syms = [m[0] for m in marks]
    df = pd.DataFrame(
        [(dataset, s, "", period, "", unit, int(n), st, int(elapsed_ms), _utcnow())
         for (s, n, st) in marks],
        columns=list(IMPORT_LOG_COLS))
    con.execute("BEGIN TRANSACTION")
    try:
        con.execute(
            "DELETE FROM import_log WHERE dataset=? AND period=? AND trade_date=? "
            "AND symbol IN (" + ",".join("?" * len(syms)) + ")",
            [dataset, period, unit] + syms)
        con.register("_mark_df", df)
        try:
            con.execute("INSERT INTO import_log SELECT * FROM _mark_df")
        finally:
            con.unregister("_mark_df")
        con.execute("COMMIT")
    except Exception:
        _rollback(con)
        raise


def replace_day_rows(con, day: _date, rows: list) -> int:
    """metrics：**一个 UTC 日 × 本批符号** 一次事务 = 删 + 插 + **写后读回核对**。

    为什么 DELETE 要带 `symbol IN (本批)`：只重跑**部分符号**时（比如上一轮有几个下载失败），
    删整天会把上一轮已经落好的其它符号的数据一起删掉，而它们的账本记着 ok
    ⇒ **静默丢数据**（账本说好、库里没有）。带符号集就只替换本批。
    为什么按日而不是按符号：一符号一次事务 = 525 次 catalog 快照/日，太贵；合并成一次。
    """
    import pandas as pd
    if not rows:
        return 0
    d0 = datetime(day.year, day.month, day.day)
    d1 = d0 + timedelta(days=1)
    df = pd.DataFrame(rows, columns=list(METRICS_COLS))
    con.execute("BEGIN TRANSACTION")
    try:
        con.register("_stage_df", df)
        try:
            con.execute(
                "DELETE FROM metrics_5m WHERE ts >= ? AND ts < ? "
                "AND symbol IN (SELECT DISTINCT symbol FROM _stage_df)", [d0, d1])
            con.execute("INSERT INTO metrics_5m SELECT * FROM _stage_df")
            got = con.execute(
                "SELECT count(*) FROM metrics_5m WHERE ts >= ? AND ts < ? "
                "AND symbol IN (SELECT DISTINCT symbol FROM _stage_df)", [d0, d1]).fetchone()[0]
        finally:
            con.unregister("_stage_df")
        if VERIFY and got != len(rows):
            raise CS.CryptoSourceError(
                f"写后核对失败：metrics_5m {day} 期望 {len(rows)} 行、实得 {got} 行")
        # 唯一性自证（DuckLake 无 UNIQUE）：(symbol, ts) 必须无重复，否则 INSERT 逻辑坏了
        dup = con.execute(
            "SELECT count(*) - count(DISTINCT (symbol, ts)) FROM metrics_5m "
            "WHERE ts >= ? AND ts < ?", [d0, d1]).fetchone()[0]
        if dup:
            raise CS.CryptoSourceError(f"写后核对失败：metrics_5m {day} 出现 {dup} 条重复键")
        con.execute("COMMIT")
    except Exception:
        _rollback(con)
        raise
    return len(rows)


def merge_funding_rows(con, month: _date, rows: list) -> dict:
    """funding：**只补缺口**（anti-join），一个月份一次事务 + 写后读回核对。

    为什么不是 DELETE+INSERT：既有 `funding` 行来自 REST（**带 `mark_price`**），
    归档没有这个字段 ⇒ 覆盖写会**丢掉 mark_price**。只插缺的既补了全史、又不动既有行，
    且重跑天然幂等（第二遍新增 0 行）。

    核对三道（都对不上就 rollback + 抛错）：
      ① `新增行数 == 本批里"库里还没有"的行数`（在事务内、插入前算，确定性）；
      ② `插入后月内行数 − 插入前月内行数 == 新增行数`（抓"静默不落库"）；
      ③ 本批每个 `(symbol, funding_time)` 插入后都能查到（抓"部分丢行"）。
    另外**交叉核对**本批与既有行重合的部分：费率不一致的条数（只报数，不判失败 ——
    归档会事后修订，且 REST 侧是交易所同一序列，差异应当极少）。
    """
    import pandas as pd
    if not rows:
        return {"staged": 0, "inserted": 0, "same": 0, "conflict": 0}
    m0 = datetime(month.year, month.month, 1)
    m1 = datetime(*month_end(month).timetuple()[:3])
    df = pd.DataFrame(rows, columns=list(FUNDING_COLS))
    out = {"staged": len(rows), "inserted": 0, "same": 0, "conflict": 0}
    con.execute("BEGIN TRANSACTION")
    try:
        con.register("_stage_df", df)
        try:
            n_before = con.execute(
                "SELECT count(*) FROM funding WHERE funding_time >= ? AND funding_time < ?",
                [m0, m1]).fetchone()[0]
            expect_new = con.execute(
                "SELECT count(*) FROM _stage_df s WHERE NOT EXISTS ("
                "  SELECT 1 FROM funding f WHERE f.symbol = s.symbol AND f.funding_time = s.funding_time)"
            ).fetchone()[0]
            out["conflict"] = con.execute(
                "SELECT count(*) FROM _stage_df s JOIN funding f "
                "ON f.symbol = s.symbol AND f.funding_time = s.funding_time "
                "WHERE f.funding_rate <> s.funding_rate").fetchone()[0]
            out["same"] = len(rows) - expect_new - out["conflict"]
            con.execute(
                "INSERT INTO funding (symbol, funding_time, funding_rate, mark_price, source) "
                "SELECT s.symbol, s.funding_time, s.funding_rate, NULL, s.source FROM _stage_df s "
                "WHERE NOT EXISTS (SELECT 1 FROM funding f "
                "  WHERE f.symbol = s.symbol AND f.funding_time = s.funding_time)")
            n_after = con.execute(
                "SELECT count(*) FROM funding WHERE funding_time >= ? AND funding_time < ?",
                [m0, m1]).fetchone()[0]
            present = con.execute(
                "SELECT count(*) FROM _stage_df s WHERE EXISTS ("
                "  SELECT 1 FROM funding f WHERE f.symbol = s.symbol AND f.funding_time = s.funding_time)"
            ).fetchone()[0]
        finally:
            con.unregister("_stage_df")
        out["inserted"] = expect_new
        if VERIFY:
            if n_after - n_before != expect_new:
                raise CS.CryptoSourceError(
                    f"写后核对失败：funding {month:%Y-%m} 区间行数 {n_before}→{n_after}"
                    f"（+{n_after - n_before}），期望新增 {expect_new} —— 疑似静默不落库")
            if present != len(rows):
                raise CS.CryptoSourceError(
                    f"写后核对失败：funding {month:%Y-%m} 本批 {len(rows)} 行里只有 {present} 行可查回")
        con.execute("COMMIT")
    except Exception:
        _rollback(con)
        raise
    return out


# ---------------------------------------------------------------- 落地（单元 = 日 / 月）

def _blank_day_stat() -> dict:
    return {"ok": 0, "absent_source": 0, "absent_recent": 0, "failed": 0, "deferred": 0,
            "rows": 0, "files": 0, "dup_rows": 0, "raw_ok": 0, "raw_bad": 0}


def land_metrics_day(con, http, day: _date, symbols: list, *,
                     fetch: Callable = fetch_bytes, today: _date | None = None,
                     write: bool = True) -> tuple[dict, list]:
    """落地**一个 UTC 日**的 metrics（逐符号下载 → 解析 → 批量入库 + 记账）。

    `con=None` 或 `write=False` ⇒ **只下载/解析、不写库不记账**（自检与试跑用）。
    返回 `(统计, 账本行)`；账本行在调用方（或本函数）按一次事务写。

    预算耗尽 ⇒ **立刻停手**（剩余记 `deferred`、不写账本），与 `加密日更.py::_budget_gate`
    的 fail-fast 纪律一致：预算用完后再逐项空转只是白烧机器时间。
    """
    stat = _blank_day_stat()
    marks: list = []
    stage: list = []
    today = today or _utcnow().date()
    t0 = time.time()
    for i, sym in enumerate(symbols):
        if http.left() <= 0:
            stat["deferred"] = len(symbols) - i
            log(f"  ⏱ metrics {day} 预算窗口耗尽 ⇒ 剩余 {stat['deferred']} 个符号未跑（下轮续）")
            break
        try:
            payload = fetch(http, metrics_url(sym, day), label=f"metrics {sym} {day}")
        except (ArchiveMissing, CS.CryptoBudgetError, CS.CryptoSourceError) as ex:
            kind = classify_error(ex)
            if kind == "defer":
                stat["deferred"] = len(symbols) - i
                log(f"  ⏱ metrics {sym} {day} 超预算未跑（下轮续）")
                break
            if kind == "missing":
                st, why = decide_absent(day, today)
                stat[why] += 1
                marks.append((sym, 0, st))
                continue
            stat["failed"] += 1
            marks.append((sym, 0, "fail"))
            log(f"  ✗ metrics {sym} {day} 下载失败：{str(ex)[:140]}")
            continue
        stat["files"] += 1
        try:
            name, text = read_zip_csv(payload, expect_name=metrics_csv_name(sym, day))
            rows, dup = parse_metrics_csv(text, symbol=sym, day=day)
        except ArchiveParseError as ex:
            # 🔴 **畸形/0 行一律记 fail**（不静默跳过、不当作成功）—— 判据自检第 ④⑤ 例就是它
            stat["failed"] += 1
            marks.append((sym, 0, "fail"))
            log(f"  ✗ metrics {sym} {day} 解析拒绝入库：{str(ex)[:160]}")
            continue
        stat["dup_rows"] += dup
        # ⚠️ **只有真落地（write=True）才写原始层**：自检/试跑模式（write=False）绝不能碰
        # 事实层 —— 2026-10-15 首版就把**合成数据**写进了 parquet_v2\raw\crypto\（已清理）：
        # 原始层是"源原样字节"的事实层，被测试数据污染比少写几行严重得多。
        if write:
            r = _raw_write(f"{day:%Y-%m-%d}", f"{sym}.metrics", payload, metrics_url(sym, day))
            stat["raw_ok"] += (r == "ok")
            stat["raw_bad"] += (r == "error")
        stage.extend(rows)
        stat["rows"] += len(rows)
        stat["ok"] += 1
        marks.append((sym, len(rows), "ok"))
    if write and con is not None and stage:
        replace_day_rows(con, day, stage)
    elapsed = int((time.time() - t0) * 1000)
    if write and con is not None:
        mark_units(con, DATASET_METRICS, METRICS_PERIOD, day, marks, elapsed)
    return stat, marks


def land_funding_month(con, http, month: _date, symbols: list, *,
                       fetch: Callable = fetch_bytes, today: _date | None = None,
                       write: bool = True) -> tuple[dict, list]:
    """落地**一个完整月**的 fundingRate（逐符号下载 → 解析 → anti-join 入库 + 记账）。"""
    stat = _blank_day_stat()
    marks: list = []
    stage: list = []
    intervals: set = set()
    today = today or _utcnow().date()
    t0 = time.time()
    for i, sym in enumerate(symbols):
        if http.left() <= 0:
            stat["deferred"] = len(symbols) - i
            log(f"  ⏱ funding {month:%Y-%m} 预算窗口耗尽 ⇒ 剩余 {stat['deferred']} 个符号未跑（下轮续）")
            break
        try:
            payload = fetch(http, funding_url(sym, month), label=f"fundingRate {sym} {month:%Y-%m}")
        except (ArchiveMissing, CS.CryptoBudgetError, CS.CryptoSourceError) as ex:
            kind = classify_error(ex)
            if kind == "defer":
                stat["deferred"] = len(symbols) - i
                log(f"  ⏱ funding {sym} {month:%Y-%m} 超预算未跑（下轮续）")
                break
            if kind == "missing":
                # 月度文件的"没有"= 该月还没发布（月内文件在下月第一个周一才出）或源侧本就没有
                st, why = decide_absent(month_end(month) - timedelta(days=1), today)
                # ⚠️ 月度文件只用**已完整月** ⇒ 最新那个月的 404 是"尚未发布"，一律 partial（重试）
                if month >= _date(today.year, today.month, 1) - timedelta(days=1):
                    st, why = "partial", "absent_recent"
                stat[why] += 1
                marks.append((sym, 0, st))
                continue
            stat["failed"] += 1
            marks.append((sym, 0, "fail"))
            log(f"  ✗ funding {sym} {month:%Y-%m} 下载失败：{str(ex)[:140]}")
            continue
        stat["files"] += 1
        try:
            name, text = read_zip_csv(payload, expect_name=funding_csv_name(sym, month))
            rows, dup, ivs = parse_funding_csv(text, symbol=sym, month=month)
        except ArchiveParseError as ex:
            stat["failed"] += 1
            marks.append((sym, 0, "fail"))
            log(f"  ✗ funding {sym} {month:%Y-%m} 解析拒绝入库：{str(ex)[:160]}")
            continue
        stat["dup_rows"] += dup
        intervals |= ivs
        if write:            # 同 metrics：自检/试跑模式绝不碰事实层（见 land_metrics_day 注释）
            r = _raw_write(f"{month:%Y-%m}-01", f"{sym}.fundingRate", payload,
                           funding_url(sym, month))
            stat["raw_ok"] += (r == "ok")
            stat["raw_bad"] += (r == "error")
        stage.extend(rows)
        stat["rows"] += len(rows)
        stat["ok"] += 1
        # 账本 `rows` 记**归档该月有的行数**（不是"本次新插了几行"）——
        # 否则重跑会写成 0，账本里"0 行的月"与"没有数据的月"长得一模一样（CD-04 的老坑）。
        marks.append((sym, len(rows), "ok"))
    if write and con is not None and stage:
        res = merge_funding_rows(con, month, stage)
        stat["inserted"] = res["inserted"]
        stat["same"] = res["same"]
        stat["conflict"] = res["conflict"]
    if intervals:
        log(f"  funding {month:%Y-%m} 归档 funding_interval_hours 取值 = {sorted(intervals)}"
            f"（既有 funding 表**没有**这一列 ⇒ 只在原始层保留；D3 口径修正时从原始层取）")
    elapsed = int((time.time() - t0) * 1000)
    if write and con is not None:
        mark_units(con, DATASET_FUNDING, "1M", month, marks, elapsed)
    return stat, marks


# ---------------------------------------------------------------- D2 账本 ↔ 归档清单对拍
#
# 工单 §5 D2（老板 2026-10-14 22:45 批、2026-10-15 实施）：把「我们以为取过 / 归档到底有没有」
# 变成**机器可判**。C3/Q12(a) 只能按 `import_log` 分档（never/broken），它**永远分不出**
# 「账本说 ok 而归档里根本没这个文件」——那才是"持久化层撒谎"的形状，只有跟源清单对拍才看得见。
#
# 判据三类（每类的修法不同；**都不是"解码失败"这类噪声**）：
#   · `no_ledger`（归档有文件 / 我们没账本）⇒ **覆盖缺口**：Q9 水位轮转还没轮到它（加轮转/加预算）
#   · `retry`    （归档有文件 / 账本记了 partial|fail）⇒ 下一轮日更会重取，不判红（**可见但不算错**）
#   · `empty`    （归档有文件 / 大小 0 字节）⇒ 源侧占位文件，下不到东西；记数不判红
#   · `extra`    （归档**没有** / 账本 ok）⇒ 🔴 **最硬的一条**：我们不是"没取"，是**记了一个源侧
#                 不存在的单元** ⇒ 账本在撒谎（URL 拼错 / 归档事后修订删件 / 数据集名写错）
#                 实测例证：`加密质检` C6 的 `fail` 里有 **744,300 条在上市日之前**（结构性不可愈），
#                 那类行**只能是**账本侧的产物 —— 本判据就是用来抓它同族的。
# 判红只认 `extra` 与 `no_ledger`；`retry`/`empty` 单列计数（**不许静默吞掉**：全都进 summary）。
#
# ⚠️ 与归档"会改历史"的关系：归档有 `updates/` 修订表，事后删件是真实存在的
#    （2022-08-08 kline / 2022-04-21 aggTrades，见官方 README）⇒ `extra` 也可能是源侧修订，
#    故 summary 里带 `extra_sample` 给出具体 (符号, 单元)，供人工三秒定性。


def s3_list_prefix(http, prefix: str, *, max_pages: int = 50) -> dict:
    """S3 ListObjectsV2 逐页列举（返回 `{keys, truncated, pages}`）。

    🔴 **必须翻页，且 `continuation-token` 必须 URL 编码** —— 两条都是实测踩出来的：
      ① 每页最多 1000 项，不翻页会**静默截断**：2026-10-14 的调研就因此把"1038 个符号目录"
         读成"973 个"、进而得出"缺 65 个符号"的**假结论**（后来撤回）；
      ② token 是 base64（含 `+` `/` `=`），不编码时 `+` 被服务端解成空格 ⇒ **HTTP 400**。
    `truncated=True` 表示页数上限先到了（结果**不完整**）——调用方**不许**拿它当"源侧没有"。
    """
    keys: list = []
    tok, pages = "", 0
    while pages < max_pages:
        url = (f"{S3_LIST}?list-type=2&prefix={_quote(prefix, safe='')}"
               + (f"&continuation-token={_quote(tok, safe='')}" if tok else ""))
        xml = fetch_bytes(http, url, label=f"list {prefix}")
        root = _ET.fromstring(xml)
        for c in root.iter(f"{_S3_KV}Contents"):
            k = c.find(f"{_S3_KV}Key")
            s = c.find(f"{_S3_KV}Size")
            if k is not None and k.text:
                keys.append((k.text, int(s.text) if s is not None and s.text else 0))
        pages += 1
        trunc = root.find(f"{_S3_KV}IsTruncated")
        if trunc is None or (trunc.text or "").strip().lower() != "true":
            return {"keys": keys, "truncated": False, "pages": pages}
        nxt = root.find(f"{_S3_KV}NextContinuationToken")
        tok = (nxt.text or "") if nxt is not None else ""
        if not tok:
            return {"keys": keys, "truncated": False, "pages": pages}
    return {"keys": keys, "truncated": True, "pages": pages}


def parse_archive_keys(keys: list, *, dataset: str, expect_symbol: str = "") -> dict:
    """把 S3 的 key 列表解析成 `{symbol: {单元: 字节数}}`（**只认 `<SYM>-<set>-<期>.zip`**）。

    `expect_symbol` 非空时做**交叉自证**：实际目录名与期望值不一致 ⇒ 记进 `mismatch[]`
    （源侧改目录布局 / 我们拼错前缀都会命中；**不许静默丢弃**）。
    返回 `{units, extras, mismatch, keys, pages, truncated}`：
      · `units`   —— `{sym: {期: 字节}}`，期 = `date`（metrics）或 `date`（该月 1 日）
      · `extras`  —— 同目录里**不匹配**的 key（如 `.zip.CHECKSUM`）⇒ 只计数，不当缺口
    """
    setname = _set_name(dataset)
    pat = re.compile(rf"^(?P<sym>[A-Z0-9_]{{2,{MAX_SYMBOL_LEN}}})-(?P<m>{re.escape(setname)})"
                     r"-(?P<per>\d{4}-\d{2}(?:-\d{2})?)\.zip$")
    units: dict = {}
    extras: list = []
    mismatch: list = []
    for key, size in keys:
        base = key.rsplit("/", 1)[-1]
        m = pat.match(base)
        if not m:
            extras.append(base)
            continue
        sym = m.group("sym")
        if expect_symbol and sym != expect_symbol:
            mismatch.append(base)
            continue
        try:
            per = parse_day(m.group("per")) if dataset == "metrics" else parse_month(m.group("per"))
        except ValueError:
            extras.append(base)                    # 期不合法（如 2026-13）⇒ 不算单元
            continue
        units.setdefault(sym, {})[per] = int(size)
    return {"units": units, "extras": extras, "mismatch": mismatch,
            "keys": len(keys), "truncated": False}


def compare_ledger_archive(units: dict, led: dict, *, dataset: str, tail: _date,
                           today: _date, win: tuple | None = None) -> dict:
    """**纯函数**：逐 (符号, 单元) 对拍「归档清单」与「账本」，返回四类计数 + 样本。

    参数：
      · `units` —— **单符号**的 `{单元: 字节数}`（来自 `parse_archive_keys(...)["units"][sym]`；
                   该符号在归档里没有目录时传 `{}`）
      · `led`   —— **单符号**的 `{单元: status}`（来自 `ledger_units(...)[sym]`）
      · `tail`  —— 窗口最新的**已发布**单元（metrics = `today − TAIL_LAG_DAYS`；
                   funding = 上一个完整月）。**晚于 tail 的单元不参与判红** —— 归档按
                   "次日/下月第一个周一"发布，把没发布的日算成缺口就是自造假红。
      · `today` —— UTC 今天（仅用于诊断打印；判红口径只看 `tail`，见下）
      · `win`   —— `(lo, hi)` **判据窗口**；`None` = 不夹。🔴 必须给：S3 列举回来的是该符号的
                   **全史**（BTCUSDT 有 4468 个 key），不夹窗口就会把"2020 年的历史还没回补"
                   算成 1594 个覆盖缺口 —— 判据会天天红成一堵墙，等于没有判据。

    🔴 `no_ledger` 只数 `≤ tail` 的单元：`tail` 之后的日**归档本来就没有**（所以不在 units 里），
       不在 units 里的东西不进这个桶，天然豁免；这里显式写出来是防止将来有人把窗口放宽。
    🔴 `extra` 也只在 `单元 < tail` 时判 —— 归档按"次日/下月第一个周一"发布，**我们当天就会写
       账本**（REST 路径 + 归档路径都写）⇒ 处在"尚未发布"窗口里的 ok **不是撒谎**，是正常的。
    🔴 `extra` 只在**该符号在归档里确实有单元**时才判：若整个符号目录返回空，那是"符号不在归档
       体系里"（CJK 目录名 / TRADIFI / 目录枚举被截断），**不是账本撒谎** —— 把它算成 extra
       会让一个前缀写错就产出几百条假红，判据就废了。空目录单列 `empty_dir` 计数。
    """
    out = {"no_ledger": [], "retry": [], "empty": [], "extra": [], "matched": 0, "empty_dir": 0}
    lo_w, hi_w = (win if win else (None, None))
    _in = (lambda d: (lo_w is None or d >= lo_w) and (hi_w is None or d <= hi_w))
    units = {d: v for d, v in units.items() if _in(d)}
    led = {d: v for d, v in led.items() if _in(d)}
    for per, size in sorted(units.items()):
        if size <= 0:
            out["empty"].append(str(per))
            continue
        st = led.get(per)
        if st is None:
            if per <= tail:
                out["no_ledger"].append(str(per))
        elif st == "ok":
            out["matched"] += 1
        else:
            out["retry"].append((str(per), st))
    if not units:
        out["empty_dir"] = 1
        return out
    for per, status in sorted(led.items()):
        if per > tail:
            continue                                # 尚未发布窗口（见 docstring 红字）
        if status == "ok" and per not in units:
            out["extra"].append(str(per))
    return out


def _key_of(dataset: str, d: _date) -> _date:
    """账本单元键：funding 按**月**归并（该月头一天）、其余按**日**。"""
    return _date(d.year, d.month, 1) if dataset == "funding" else d


#: 账本状态"取最好"的排序（`ledger_units` 月归并、`ledger_units_any` 多路径并集都用它）
_STATUS_RANK = {"ok": 2, "partial": 1, "fail": 0}


def ledger_units(con, dataset: str, lo: _date, hi: _date) -> dict:
    """账本按符号归组：`{symbol: {单元: status}}`（**全状态**，不只 ok —— D2 要分档）。

    🔴 `dataset` 必须是 `import_log.dataset` 的**真名**（实测口径，2026-10-15 逐表点数）：

      | 归档数据集 | 生产侧真正落地的账本 dataset | 键列 |
      |:--|:--|:--|
      | `metrics`（daily 统计族） | **`kline`（freq='5m'）** —— 同一份 5 分钟归档的 OHLCV 部分 | `freq` |
      |                          | `metrics_5m` —— **只有归档路径**才写的统计族本身 | `period` |
      | `funding`（monthly 费率） | **`funding`** —— REST 路径与归档路径**共用**这张表 | 无（`period`/`freq` 皆空） |

      ⚠️ 只认 `metrics_5m` 是**错的**：实测它只有 2 行（归档路径刚接上），而 5m 的覆盖
      全在 `kline`（58,936 行 / 457 符号）⇒ 对拍会产出满屏假缺口（12 符号 × 7 日 = 84 个
      "归档有/我们无账本"，实测**就是这么来的**）。
      ⚠️ 只认 `kline` 也不够：归档补的**统计族**落在 `metrics_5m` ⇒ 两条都要认（见 `ledger_units_any`）。
    """
    col = "freq" if dataset == "kline" else "period"
    val = {"kline": "5m", "metrics_5m": METRICS_PERIOD}.get(dataset, "")
    rows = con.execute(
        f"SELECT symbol, trade_date, status FROM import_log "
        f"WHERE dataset=? AND {col}=? AND trade_date >= ? AND trade_date <= ?",
        [dataset, val, lo, hi]).fetchall()
    out: dict = {}
    for s, d, st in rows:
        # ⚠️ 月归并时同一个月会有多行（逐日账本）⇒ **取最好状态**（ok > partial > fail），
        # 不能"后写的覆盖先写的" —— 否则同月里先 ok 后 fail 会翻成 fail（实测自检抓到）。
        slot = out.setdefault(s, {})
        k = _key_of(dataset, d)
        if k not in slot or _STATUS_RANK.get(st, -1) > _STATUS_RANK.get(slot[k], -1):
            slot[k] = st
    return out


def ledger_units_any(con, dataset: str, lo: _date, hi: _date) -> dict:
    """`{symbol: {单元: status}}`，把**所有能证明这一格取到过的账本路径**并起来。

    并的规则（每条都对应实测事实，不是"想当然"）：
      · 归档 `metrics` ← `kline(freq=5m)` **或** `metrics_5m`：同一份归档文件的两条落地路径；
      · 归档 `funding` ← `funding`（REST + 归档共用，按**月**归并）。
    并集取"最好状态"（ok > partial > fail）：一格只要有一条路径说 ok，就算**取到过**
    —— D2 问的是"我们有没有取到"，不是"哪条路径取的"。反之全部都非 ok 才算 retry。
    """
    names = ("kline", "metrics_5m") if dataset == "metrics" else ("funding",)
    out: dict = {}
    for nm in names:
        for sym, units in ledger_units(con, nm, lo, hi).items():
            slot = out.setdefault(sym, {})
            for u, st in units.items():
                if u not in slot or _STATUS_RANK.get(st, -1) > _STATUS_RANK.get(slot[u], -1):
                    slot[u] = st
    return out


def order_symbols_by_ledger(con, dataset: str, symbols: list, *, lo: _date, hi: _date) -> list:
    """把符号按**账本新鲜度**升序排（最落后/从没取过的在最前）——照 `加密日更.py` 的 Q9(a) 口径。

    🔴 **为什么需要**（不排的后果实测过）：`--limit 300` 缺省按 `symbol_meta` 的字母序取，
    而 `--limit` 是**每轮预算不够时的截断** ⇒ 字母序每轮都从头开始，
    **尾部那批符号永远轮不到**（与 `加密日更.py` 2026-10-14 实测的"固定一批永远轮不上"同形）。
    排序键 = 该符号在**本数据集**已记账的最新单元（`max(日期)`），**没有账本记录的排最前**（= 从没取过）。

    ⚠️ 与 `加密日更.py::sort_by_watermark` 同一设计：**账本即游标，不新增状态文件**。
    """
    led = ledger_units_any(con, dataset, lo, hi)
    far = _date(1970, 1, 1)

    def key_of(sym: str):
        units = led.get(sym) or {}
        last = max(units) if units else far
        return (last, sym)          # 同水位按符号名稳定排序（**不许随机**，否则复现不了）

    return sorted(symbols, key=key_of)


def source_check(con, http, datasets: tuple, symbols: list, *, m_start: _date, m_end: _date,
                 f_start: _date, f_end: _date, today: _date, sample: int = 10,
                 compare_symbols: list | None = None) -> dict:
    """跑 D2 对拍：**每个数据集每个符号 1 次 S3 列举**（= `len(symbols)` 次 HTTP/数据集）。

    `sample > 0` ⇒ 只取前 N 个符号（S3 列举按符号、免鉴权、零成本，但 525 符号 × 2 数据集
    全量跑一遍没必要 —— 它是**抽检**判据）。
    `compare_symbols` 非空 ⇒ 只对**这些符号**做账本对拍（S3 清单仍然全列，用于报 `empty_dir`）
    —— 这是给 `--compare-symbols` 用的：把"源说了算"（零成本列举）与"我们记了什么"分开。
    """
    sets = symbols[:sample] if sample and sample > 0 else list(symbols)
    cmpset = set(compare_symbols) if compare_symbols else None
    report: dict = {"symbols_checked": len(sets), "datasets": {}, "verdict": "PASS",
                    "truncated": 0, "by_dataset": {}}
    for ds in datasets:
        lo, hi = (m_start, m_end) if ds == "metrics" else (f_start, f_end)
        tail = (today - timedelta(days=TAIL_LAG_DAYS)) if ds == "metrics" else f_end
        agg = {"no_ledger": 0, "retry": 0, "empty": 0, "extra": 0, "matched": 0,
               "empty_dir": 0, "no_ledger_sample": [], "extra_sample": [], "keys": 0,
               "pages": 0, "mismatch": 0, "truncated": False, "symbols": 0}
        led_all = ledger_units_any(con, ds, lo, hi)
        for sym in sets:
            pre = f"{ARCHIVE_SET[ds][0]}/{_set_name(ds)}/{sym}/"
            res = s3_list_prefix(http, f"data/futures/um/{pre}")
            if res["truncated"]:
                agg["truncated"] = True
            agg["keys"] += len(res["keys"])
            agg["pages"] += res["pages"]
            parsed = parse_archive_keys(res["keys"], dataset=ds, expect_symbol=sym)
            agg["mismatch"] += len(parsed["mismatch"])
            agg["symbols"] += 1
            units = parsed["units"].get(sym, {})
            if cmpset is not None and sym not in cmpset:
                continue                       # 只列清单、不对账（见 docstring）
            one = compare_ledger_archive(units, led_all.get(sym, {}), dataset=ds,
                                         tail=tail, today=today, win=(lo, hi))
            for k in ("no_ledger", "retry", "empty", "extra", "matched", "empty_dir"):
                agg[k] += one[k] if isinstance(one[k], int) else len(one[k])
            agg["no_ledger_sample"] += [(sym,) + tuple(str(x) for x in one["no_ledger"][:3])]
            agg["extra_sample"] += [(sym,) + tuple(str(x) for x in one["extra"][:3])]
        agg["no_ledger_sample"] = agg["no_ledger_sample"][:10]
        agg["extra_sample"] = agg["extra_sample"][:10]
        report["datasets"][ds] = agg
        report["by_dataset"][ds] = {
            "no_ledger": agg["no_ledger"], "retry": agg["retry"], "empty": agg["empty"],
            "extra": agg["extra"], "matched": agg["matched"], "empty_dir": agg["empty_dir"]}
        if agg["no_ledger"] or agg["extra"] or agg["truncated"]:
            report["verdict"] = "FAIL"
    return report


# ---------------------------------------------------------------- 自检

def self_test() -> int:
    r"""判据自证（**不联网、不连库**）：解析 / 计划 / 缺件策略 / 落地循环的负例。

    每条判据都对应一类真实畸形或一次真事故（见注释）；`--self-test` 有任何一条不符
    即 rc=1 —— 并且**故意改坏实现里的判据就会立刻变红**（红例证明脚本在
    `工作区\工单清算_20261015\_d1_红例证明.py`）。
    """
    ok = True
    checks = 0

    def chk(name: str, got, want) -> None:
        nonlocal ok, checks
        checks += 1
        if got != want:
            ok = False
            print(f"  ✗ {name}：实得 {got!r}（期望 {want!r}）")
        else:
            print(f"  ✓ {name}")

    def chk_raises(name: str, fn, *a, **kw) -> None:
        """断言"被拒绝"。接受 `ArchiveParseError`（文件畸形）或 `ValueError`（入参非法）——
        两者都必须是**显式拒绝**；任何"照样返回"都判红。
        """
        nonlocal ok, checks
        checks += 1
        try:
            r = fn(*a, **kw)
        except (ArchiveParseError, ValueError) as ex:
            print(f"  ✓ {name}（拒绝：{type(ex).__name__}: {str(ex)[:52]}）")
            return
        except Exception as ex:                                           # noqa: BLE001
            ok = False
            print(f"  ✗ {name}：抛的是 {type(ex).__name__}（应为 ArchiveParseError/ValueError）：{ex}")
            return
        ok = False
        print(f"  ✗ {name}：**没有拒绝**，返回了 {str(r)[:80]}")

    print("【① 目录/文件名解析（含月份补零、符号大小写）】")
    chk("metrics URL（小写符号 ⇒ 全大写文件名）",
        metrics_url("btcusdt", _date(2026, 10, 13)),
        f"{ARCHIVE_BASE}/daily/metrics/BTCUSDT/BTCUSDT-metrics-2026-10-13.zip")
    chk("metrics URL（月/日补零：1 月 5 日）",
        metrics_url("BTCUSDT", _date(2026, 1, 5)).rsplit("/", 1)[-1],
        "BTCUSDT-metrics-2026-01-05.zip")
    chk("funding URL（月份补零 + 小写符号）",
        funding_url("ethusdt", parse_month("2026-9")),
        f"{ARCHIVE_BASE}/monthly/fundingRate/ETHUSDT/ETHUSDT-fundingRate-2026-09.zip")
    chk("月份解析 '2026-1' == '2026-01'", parse_month("2026-1"), parse_month("2026-01"))
    chk("日期解析 '20261013' == '2026-10-13'", parse_day("20261013"), _date(2026, 10, 13))
    chk("--start 写日也能给 funding 定月（'2026-10-01' ⇒ 2026-10）",
        month_of("2026-10-01"), month_of("2026-10"))
    chk("months_back 跨年（2026-01 往前 1 月 = 2025-12）",
        months_back(parse_month("2026-01"), 1), parse_month("2025-12"))
    chk("months_back 0 月 = 原月", months_back(parse_month("2026-10"), 0), parse_month("2026-10"))
    chk_raises("非法符号（路径穿越）被拒", metrics_url, "BTC/USDT", _date(2026, 10, 13))
    chk_raises("非法符号（含 .. ）被拒", norm_symbol, "..")
    _good_s, _bad_s = partition_symbols(["BTCUSDT", "btcusdt", "我踏马来了USDT", "../etc"])
    chk("CJK 名符号不崩整轮：切出来单列（实测 symbol_meta 里有）", (_good_s, _bad_s),
        (["BTCUSDT", "BTCUSDT"], ["我踏马来了USDT", "../etc"]))
    chk_raises("非法月份 2026-13 被拒", parse_month, "2026-13")
    chk_raises("非法日期 2026-02-30 被拒", parse_day, "2026-02-30")

    print("\n【② 已入库的日子幂等跳过 / 计划夹取】")
    today = _date(2026, 10, 15)
    chk("done 里的日子被跳过（幂等）",
        plan_days(_date(2026, 10, 10), _date(2026, 10, 14), None,
                  {_date(2026, 10, 13), _date(2026, 10, 14)}, today),
        [_date(2026, 10, 12), _date(2026, 10, 11), _date(2026, 10, 10)])
    chk("上界夹到 today−TAIL_LAG（不请求尚未发布的日）",
        plan_days(_date(2026, 10, 1), _date(2026, 10, 31), None, set(), today)[0],
        _date(2026, 10, 13))
    chk("下界夹到上市日（不请求上市前的日）",
        plan_days(_date(2020, 1, 1), _date(2020, 9, 30), _date(2020, 9, 20), set(), today)[-1],
        _date(2020, 9, 20))
    chk("下界夹到归档物理起点（metrics floor 2020-09-01）",
        plan_days(_date(2019, 1, 1), _date(2020, 12, 31), None, set(), today)[-1],
        METRICS_FLOOR)
    chk("空窗口 ⇒ 空计划（不许报出负数量）",
        plan_days(_date(2026, 10, 14), _date(2026, 10, 20), None, set(), today), [])
    chk("月份计划只跑**已完整**的月（今天所在月排除）",
        plan_months(_date(2026, 8, 1), _date(2026, 12, 31), None, set(), today)[0],
        _date(2026, 9, 1))
    chk("月份计划同样跳过 done",
        plan_months(_date(2026, 7, 1), _date(2026, 9, 30), None, {_date(2026, 9, 1)}, today),
        [_date(2026, 8, 1), _date(2026, 7, 1)])
    # `--limit` 切片（每数据集各一份）—— 防"前一个数据集吃光额度、后一个不跑"
    chk("limit=None ⇒ 不限", take_files_left(["A", "B"], None), (["A", "B"], None))
    chk("limit=1 于 3 项 ⇒ 只取 1、额度归 0", take_files_left(["A", "B", "C"], 1), (["A"], 1))
    chk("额度用尽 ⇒ 一个都不取（不报负数）", take_files_left(["A", "B"], 0), ([], 0))
    chk("空列表不报错", take_files_left([], 5), ([], 5))

    print("\n【③ 下载失败 ⇒ 如实计 fail（不静默跳过）】")
    chk("网络错误归类 fail", classify_error(CS.CryptoSourceError("连接超时")), "fail")
    chk("超预算归类 defer（不是 fail）", classify_error(CS.CryptoBudgetError("超预算")), "defer")
    chk("404 归类 missing", classify_error(ArchiveMissing("HTTP 404")), "missing")

    class _FakeHttp:
        def __init__(self, left_s=100.0):
            self._l = left_s
            self.calls = 0

        def left(self):
            return self._l

    def _boom(http, url, *, label=""):
        raise CS.CryptoSourceError("连接被重置")

    def _empty(http, url, *, label=""):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(metrics_csv_name("BTCUSDT", _date(2026, 10, 13)),
                        ",".join(METRICS_SRC) + "\n")
        return buf.getvalue()

    def _one_row(http, url, *, label=""):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(metrics_csv_name("BTCUSDT", _date(2026, 10, 13)),
                        ",".join(METRICS_SRC) + "\n"
                        "2026-10-13 00:00:00,BTCUSDT,93000.1,7500000000.1,1.5,1.6,1.4,0.9\n")
        return buf.getvalue()

    st, marks = land_metrics_day(None, _FakeHttp(), _date(2026, 10, 13), ["BTCUSDT"],
                                 fetch=_boom, today=today, write=False)
    chk("下载失败：统计 failed=1 且**不记 ok**", (st["failed"], st["ok"]), (1, 0))
    chk("下载失败：账本行 status='fail'（不是静默跳过 ⇒ 无账本行）",
        marks, [("BTCUSDT", 0, "fail")])

    print("\n【④ 解析出 0 行 ⇒ 判异常（不当作成功）】")
    chk_raises("metrics 只有表头 ⇒ 拒", parse_metrics_csv,
               "create_time,symbol,sum_open_interest,sum_open_interest_value,"
               "count_toptrader_long_short_ratio,sum_toptrader_long_short_ratio,"
               "count_long_short_ratio,sum_taker_long_short_vol_ratio\n",
               symbol="BTCUSDT", day=_date(2026, 10, 13))
    st2, marks2 = land_metrics_day(None, _FakeHttp(), _date(2026, 10, 13), ["BTCUSDT"],
                                   fetch=_empty, today=today, write=False)
    chk("0 行的文件在落地循环里记 fail（不当作成功）", (st2["failed"], st2["ok"], marks2),
        (1, 0, [("BTCUSDT", 0, "fail")]))
    # 正例（防判据过严）：成员名正确 + 1 行合法 ⇒ 必须 ok=1、rows=1
    st3, marks3 = land_metrics_day(None, _FakeHttp(), _date(2026, 10, 13), ["BTCUSDT"],
                                   fetch=_one_row, today=today, write=False)
    chk("正常文件走通（ok=1 / rows=1 / status='ok'）",
        (st3["ok"], st3["rows"], marks3), (1, 1, [("BTCUSDT", 1, "ok")]))
    # 🔴 回归：**zip 名当成员名**（首版真 bug，每个文件都会被误拒）
    chk_raises("zip 名当内层成员名 ⇒ 拒（防 .zip/.csv 混淆回归）", read_zip_csv,
               _one_row(None, None), expect_name=metrics_zip_name("BTCUSDT", _date(2026, 10, 13)))

    print("\n【⑤ 畸形 CSV（负数/缺列/错符号/错日/自相矛盾）⇒ 拒绝入库】")
    _H = ("create_time,symbol,sum_open_interest,sum_open_interest_value,"
          "count_toptrader_long_short_ratio,sum_toptrader_long_short_ratio,"
          "count_long_short_ratio,sum_taker_long_short_vol_ratio")

    def _csv(*lines: str) -> str:
        return _H + "\n" + "\n".join(lines) + "\n"

    _good = "2026-10-13 00:00:00,BTCUSDT,93000.1,7500000000.1,1.5,1.6,1.4,0.9"
    chk("正常行可解析（正例，防判据过严）",
        len(parse_metrics_csv(_csv(_good), symbol="BTCUSDT", day=_date(2026, 10, 13))[0]), 1)
    chk_raises("持仓量为负 ⇒ 拒", parse_metrics_csv,
               _csv("2026-10-13 00:05:00,BTCUSDT,-1,7500000000.1,1.5,1.6,1.4,0.9"),
               symbol="BTCUSDT", day=_date(2026, 10, 13))
    chk_raises("比率为负 ⇒ 拒", parse_metrics_csv,
               _csv("2026-10-13 00:05:00,BTCUSDT,93000.1,7500000000.1,-1.5,1.6,1.4,0.9"),
               symbol="BTCUSDT", day=_date(2026, 10, 13))
    chk_raises("缺列 ⇒ 拒", parse_metrics_csv,
               "create_time,symbol,sum_open_interest\n2026-10-13 00:00:00,BTCUSDT,93000.1\n",
               symbol="BTCUSDT", day=_date(2026, 10, 13))
    chk_raises("符号列不符 ⇒ 拒", parse_metrics_csv,
               _csv(_good.replace("BTCUSDT", "ETHUSDT")),
               symbol="BTCUSDT", day=_date(2026, 10, 13))
    chk_raises("create_time 不属于请求日 ⇒ 拒", parse_metrics_csv,
               _csv(_good.replace("2026-10-13", "2026-10-12")),
               symbol="BTCUSDT", day=_date(2026, 10, 13))
    chk_raises("非数值 ⇒ 拒", parse_metrics_csv,
               _csv("2026-10-13 00:00:00,BTCUSDT,abcd,7500000000.1,1.5,1.6,1.4,0.9"),
               symbol="BTCUSDT", day=_date(2026, 10, 13))
    chk_raises("同键不同值（自相矛盾）⇒ 拒", parse_metrics_csv,
               _csv(_good, _good.replace("93000.1", "93001.9")),
               symbol="BTCUSDT", day=_date(2026, 10, 13))
    # ── ⑨ 空数值（2026-10-15 老板批准的放宽，**只到"空"这一格**）────────────────────────
    # 实测依据：归档 metrics 里 5 个符号的 2026-10-13 有比率列为 ''（PUMPBTCUSDT 等）
    # ⇒ 原实现整份 zip 判 fail（其他列也丢、每轮重判）。放开的**只有空值**：
    print("\n【⑨ 空数值 ⇒ NULL（只放宽到这一格）】")
    _empty_ratio = _csv("2026-10-13 00:05:00,BTCUSDT,93000.1,7500000000.1,,1.6,1.4,")
    _er_rows, _ = parse_metrics_csv(_empty_ratio, symbol="BTCUSDT", day=_date(2026, 10, 13))
    chk("比率列为空 ⇒ 记 NULL（不再整份拒）",
        (_er_rows[0][5], _er_rows[0][6], _er_rows[0][7], _er_rows[0][8]), (None, 1.6, 1.4, None))
    chk("同一行**非空**的列照常入库（持仓量/主动买卖不被空值连累）",
        (_er_rows[0][3], _er_rows[0][4]), (93000.1, 7500000000.1))
    chk_raises("空值放宽**不覆盖**非空非数：`abcd` 仍拒", parse_metrics_csv,
               _csv("2026-10-13 00:05:00,BTCUSDT,93000.1,7500000000.1,abcd,1.6,1.4,0.9"),
               symbol="BTCUSDT", day=_date(2026, 10, 13))
    chk_raises("空值放宽**不覆盖**负数：比率 −1.5 仍拒", parse_metrics_csv,
               _csv("2026-10-13 00:05:00,BTCUSDT,93000.1,7500000000.1,-1.5,1.6,1.4,0.9"),
               symbol="BTCUSDT", day=_date(2026, 10, 13))
    chk_raises("**持仓量/持仓额不许空**（主体列空了说明文件不对）", parse_metrics_csv,
               _csv("2026-10-13 00:05:00,BTCUSDT,,7500000000.1,1.5,1.6,1.4,0.9"),
               symbol="BTCUSDT", day=_date(2026, 10, 13))
    chk_raises("空值放宽**不覆盖** NaN/inf 形态", parse_metrics_csv,
               _csv("2026-10-13 00:05:00,BTCUSDT,93000.1,7500000000.1,NaN,1.6,1.4,inf"),
               symbol="BTCUSDT", day=_date(2026, 10, 13))
    chk_raises("zip 不是 zip ⇒ 拒", read_zip_csv, b"not a zip at all")
    chk_raises("zip 成员名不符 ⇒ 拒", read_zip_csv,
               _empty(None, None), expect_name="WRONG-name.csv")

    print("\n【⑥ 归档实测形态：整行重复去重 + 毫秒截断】")
    chk("整行重复 ⇒ 去重（2020-09-01 实测 576 行 = 288 唯一 ×2）",
        parse_metrics_csv(_csv(_good, _good), symbol="BTCUSDT",
                          day=_date(2026, 10, 13))[1], 1)
    _f = ("calc_time,funding_interval_hours,last_funding_rate\n"
          "1788220800005,8,0.00008482\n1788249600000,8,-0.0001\n")
    frows, fdup, fiv = parse_funding_csv(_f, symbol="BTCUSDT", month=parse_month("2026-09"))
    chk("资金费毫秒截断到秒（.005 ⇒ 00:00:00）", frows[0][1], datetime(2026, 9, 1, 0, 0, 0))
    chk("资金费**允许负值**（不能像 metrics 那样判负）", frows[1][2], -0.0001)
    chk("funding_interval_hours 被带出（=D3 的输入）", fiv, {8})
    chk("funding 行里 mark_price 为 None（归档无此字段）", frows[0][3], None)
    chk("funding zip 成员名解析（补零）", funding_zip_name("BTCUSDT", parse_month("2026-9")),
        "BTCUSDT-fundingRate-2026-09.zip")
    chk_raises("funding calc_time 是秒级（单位变了）⇒ 拒", parse_funding_csv,
               "calc_time,funding_interval_hours,last_funding_rate\n1788220800,8,0.0001\n",
               symbol="BTCUSDT", month=parse_month("2026-09"))
    chk_raises("funding 时间不在该月 ⇒ 拒", parse_funding_csv,
               "calc_time,funding_interval_hours,last_funding_rate\n1788220800005,8,0.0001\n",
               symbol="BTCUSDT", month=parse_month("2026-10"))
    chk_raises("funding interval 非正整数 ⇒ 拒", parse_funding_csv,
               "calc_time,funding_interval_hours,last_funding_rate\n1788220800005,0,0.0001\n",
               symbol="BTCUSDT", month=parse_month("2026-09"))

    print("\n【⑦ 404 缺件策略（源侧没有 ≠ 我们失败）】")
    chk("老日子的 404 ⇒ ok/0（不再重试）", decide_absent(_date(2021, 5, 1), today),
        ("ok", "absent_source"))
    chk("近 30 天内的 404 ⇒ partial/0（下轮重试，不冻结）",
        decide_absent(today - timedelta(days=3), today), ("partial", "absent_recent"))
    chk("今天−2 的 404 ⇒ partial（尚未发布）", decide_absent(today - timedelta(days=2), today),
        ("partial", "absent_recent"))

    # ── ⑧ D2：账本 ↔ S3 归档清单对拍（工单 §5 D2） ────────────────────────────────────
    # 每条判据都对应一类**性质完全不同**的缺口（修法不同）—— 混在一起就分不清该"加轮转"
    # 还是"查账本"。判据能红：故意把任一条的分类改错 ⇒ 本段立刻 rc=1
    # （红例证明：`工作区\工单清算_20261015\_d2_红例证明.py`）。
    print("\n【⑧ D2 账本 ↔ 归档清单对拍】")
    _mk = lambda per: f"data/futures/um/daily/metrics/BTCUSDT/BTCUSDT-metrics-{per}.zip"
    class _FakeS3:
        """与真 `HttpClient` 同接口的假货（只实现 `left/calls`；`fetch_bytes` 用不上）。"""

        def __init__(self):
            self.calls = 0

        def left(self):
            return 999.0

    _resp1 = (b'<?xml version="1.0" encoding="UTF-8"?>'
              b'<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
              b'<IsTruncated>true</IsTruncated><NextContinuationToken>1+ab/cd=</NextContinuationToken>'
              b'<Contents><Key>a.zip</Key><Size>11</Size></Contents></ListBucketResult>')
    _resp2 = (b'<?xml version="1.0" encoding="UTF-8"?>'
              b'<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
              b'<IsTruncated>false</IsTruncated>'
              b'<Contents><Key>b.zip</Key><Size>22</Size></Contents></ListBucketResult>')
    _urls: list = []

    def _fake_fetch(http, url, *, label=""):
        _urls.append(url)
        return _resp1 if len(_urls) == 1 else _resp2

    _orig_fetch = globals()["fetch_bytes"]
    globals()["fetch_bytes"] = _fake_fetch
    try:
        _r = s3_list_prefix(_FakeS3(), "data/futures/um/daily/metrics/BTCUSDT/")
    finally:
        globals()["fetch_bytes"] = _orig_fetch
    chk("S3 列举**翻页**（两页都取到，不许静默截断）", [_k for _k, _s in _r["keys"]], ["a.zip", "b.zip"])
    chk("continuation-token 被 URL 编码（+ 不许原样发出 ⇒ 服务端 400）",
        "continuation-token=1%2Bab%2Fcd%3D" in _urls[1], True)
    chk("翻页到底 ⇒ truncated=False", _r["truncated"], False)
    chk("页数上限先到 ⇒ truncated=True（调用方不许当'源侧没有'）",
        s3_list_prefix(_FakeS3(), "x/", max_pages=0)["truncated"], True)

    _keys = [(_mk("2026-10-13"), 11508), (_mk("2026-10-12"), 11500),          # 真单元 ×2
             (_mk("2026-10-13") + ".CHECKSUM", 80),                             # extras
             (_mk("2026-10-13").replace("metrics", "klines"), 999),             # extras（别数据集）
             (_mk("2026-13-01"), 1),                                            # extras（非法期）
             (_mk("2026-10-11").replace("BTCUSDT", "OTHERUSDT"), 5)]            # mismatch（别符号）
    _p = parse_archive_keys(_keys, dataset="metrics", expect_symbol="BTCUSDT")
    chk("归档清单解析出 2 个真单元（CHECKSUM/别的数据集/非法期都不算）",
        sorted(str(k) for k in _p["units"]["BTCUSDT"]), ["2026-10-12", "2026-10-13"])
    chk("不匹配的 key 单列 extras（CHECKSUM / 别数据集 / 非法期 各 1）", len(_p["extras"]), 3)
    chk("符号与期望不符 ⇒ 单列 mismatch（既不算单元、也不算 extras）",
        (_p["mismatch"], sorted(_p["units"])), (["OTHERUSDT-metrics-2026-10-11.zip"], ["BTCUSDT"]))
    chk("目录名与期望符号不符 ⇒ 记 mismatch（不许静默丢）",
        len(parse_archive_keys([(_mk("2026-10-13").replace("BTCUSDT", "OTHERUSDT"), 5)],
                               dataset="metrics", expect_symbol="BTCUSDT")["mismatch"]), 1)

    _tail, _today = _date(2026, 10, 13), _date(2026, 10, 15)
    _win = (_date(2026, 10, 1), _date(2026, 10, 13))

    def _cmp(units, led, **kw):
        return compare_ledger_archive(units, led, dataset="metrics",
                                      tail=kw.pop("tail", _tail),
                                      today=kw.pop("today", _today),
                                      win=kw.pop("win", _win), **kw)

    _u = {_date(2026, 10, 13): 1, _date(2026, 10, 12): 1}
    _c = _cmp(_u, {_date(2026, 10, 13): "ok"})
    chk("归档有 + 账本 ok ⇒ matched", (_c["matched"], _c["no_ledger"], _c["extra"]), (1, ["2026-10-12"], []))
    chk("归档有 + 账本无据 ⇒ no_ledger（覆盖缺口：加轮转/加预算）",
        _c["no_ledger"], ["2026-10-12"])
    _c = _cmp(_u, {_date(2026, 10, 13): "ok", _date(2026, 10, 12): "partial"})
    chk("归档有 + 账本 partial ⇒ retry（不判红，但**不许静默吞**）",
        (_c["retry"], _c["no_ledger"]), ([("2026-10-12", "partial")], []))
    _c = _cmp(_u, {_date(2026, 10, 13): "ok", _date(2026, 10, 12): "fail"})
    chk("归档有 + 账本 fail ⇒ 同样进 retry", len(_c["retry"]), 1)
    _c = _cmp({_date(2026, 10, 13): 0}, {_date(2026, 10, 13): "ok"})
    chk("归档有 + 0 字节 ⇒ empty（源侧占位，不算缺口）", (_c["empty"], _c["matched"]), (["2026-10-13"], 0))
    _c = _cmp({_date(2026, 10, 12): 1}, {_date(2026, 10, 13): "ok"})
    chk("🔴 归档**没有**这一格 + 账本 ok ⇒ extra（账本在撒谎：我们不是没取）",
        _c["extra"], ["2026-10-13"])
    _c = _cmp({}, {_date(2026, 10, 13): "ok"})
    chk("整符号目录空（前缀写错/符号不在归档体系）⇒ 只记 empty_dir，**不产出 extra 假红**",
        (_c["empty_dir"], _c["extra"]), (1, []))
    _c = _cmp({}, {_date(2026, 10, 14): "ok"})
    chk("归档尚未发布窗口内的 ok **不算撒谎**（归档滞后 2 天，当天就写账本是正常的）",
        _c["extra"], [])
    _c = _cmp({_date(2026, 10, 14): 1}, {}, win=(_date(2026, 10, 1), _date(2026, 10, 14)))
    chk("归档有但**晚于 tail**（不该参与判红）⇒ 不记 no_ledger", _c["no_ledger"], [])
    _c = _cmp({_date(2020, 9, 1): 1}, {})
    chk("🔴 窗口外的归档单元不许算缺口（BTCUSDT 全史 4468 key ⇒ 不夹窗口会红成一堵墙）",
        (_c["no_ledger"], _c["empty_dir"]), ([], 1))
    _c = _cmp({}, {})
    chk("空对空 ⇒ 全 0（不许出现负计数或异常）",
        (_c["matched"], len(_c["no_ledger"]), len(_c["retry"]), len(_c["empty"]), len(_c["extra"])),
        (0, 0, 0, 0, 0))
    _f = parse_archive_keys(
        [("BTCUSDT-fundingRate-2026-09.zip", 9), ("BTCUSDT-fundingRate-2026-9.zip", 9)],
        dataset="funding", expect_symbol="BTCUSDT")
    chk("funding 归档期解析（补零写法；不补零的写法不算单元）",
        sorted(str(k) for k in _f["units"]["BTCUSDT"]), ["2026-09-01"])

    # ── 账本单元键 / 多路径并集（2026-10-15 实测踩到的真错：只认 metrics_5m ⇒ 满屏假缺口）──
    chk("kline 单元键 = 当日", _key_of("kline", _date(2026, 10, 13)), _date(2026, 10, 13))
    chk("funding 单元键 = 该月 1 日（月粒度归档 ↔ 逐日账本）",
        _key_of("funding", _date(2026, 10, 13)), _date(2026, 10, 1))

    class _FakeCon:
        """假连接：按 SQL 里的 `dataset=?` 字面值返回预置行（只为验并集规则）。"""

        def __init__(self, rows_by_ds):
            self.by_ds = rows_by_ds

        def execute(self, sql, params):
            ds = params[0]
            class _R:
                def __init__(self, rows):
                    self.rows = rows

                def fetchall(self):
                    return self.rows
            return _R(self.by_ds.get(ds, []))

    _lo, _hi = _date(2026, 10, 1), _date(2026, 10, 15)
    _fc = _FakeCon({
        "kline": [("BTCUSDT", _date(2026, 10, 13), "ok"),
                  ("ETHUSDT", _date(2026, 10, 13), "partial")],
        "metrics_5m": [("ETHUSDT", _date(2026, 10, 13), "ok"),
                       ("SOLUSDT", _date(2026, 10, 13), "ok")],
    })
    _u = ledger_units_any(_fc, "metrics", _lo, _hi)
    chk("多路径取并集：kline 说 ok ⇒ 认", _u["BTCUSDT"][_date(2026, 10, 13)], "ok")
    chk("多路径取并集：kline partial + metrics_5m ok ⇒ **取最好**（ok）",
        _u["ETHUSDT"][_date(2026, 10, 13)], "ok")
    chk("只有归档路径写过的符号也认（metrics_5m）", _u["SOLUSDT"][_date(2026, 10, 13)], "ok")
    _fc2 = _FakeCon({"kline": [("BTCUSDT", _date(2026, 10, 13), "fail")],
                     "metrics_5m": [("BTCUSDT", _date(2026, 10, 13), "partial")]})
    chk("两条路径都没 ok ⇒ 取较好的那个（partial，进 retry 不进 matched）",
        ledger_units_any(_fc2, "metrics", _lo, _hi)["BTCUSDT"][_date(2026, 10, 13)], "partial")
    _fc3 = _FakeCon({"funding": [("BTCUSDT", _date(2026, 4, 17), "ok"),
                                 ("BTCUSDT", _date(2026, 4, 18), "fail")]})
    chk("funding 逐日账本 ⇒ 归并成月单元（同月有 ok 即 ok；fail 不覆盖 ok）",
        ledger_units_any(_fc3, "funding", _lo, _hi)["BTCUSDT"], {_date(2026, 4, 1): "ok"})

    # ── 候选排序（Q9 同形）：`--limit` 是截断 ⇒ 不排序会让尾部符号永远轮不到 ──────────────
    _fc4 = _FakeCon({
        "kline": [("AAAUSDT", _date(2026, 10, 13), "ok"),
                  ("BBBUSDT", _date(2026, 10, 1), "ok"),
                  ("CCCUSDT", _date(2026, 10, 8), "ok")],
        "metrics_5m": []})
    chk("候选按账本水位升序：最落后在最前、**从没取过的排最前**",
        order_symbols_by_ledger(_fc4, "metrics",
                               ["AAAUSDT", "BBBUSDT", "CCCUSDT", "DDDUSDT"],
                               lo=_lo, hi=_hi),
        ["DDDUSDT", "BBBUSDT", "CCCUSDT", "AAAUSDT"])
    chk("水位全平时按**符号名**稳定排序（不许随机 ⇒ 复现不了）",
        order_symbols_by_ledger(_FakeCon({"kline": [], "metrics_5m": []}), "metrics",
                                ["BBB", "AAA", "CCC"], lo=_lo, hi=_hi),
        ["AAA", "BBB", "CCC"])

    print(f"\n自检：{checks} 条判据" + ("全部通过" if ok else "**有失败**"))
    return 0 if ok else 1


# ---------------------------------------------------------------- CLI

def parse_args(argv: list) -> dict:
    a = {"dry_run": False, "symbols": "", "datasets": "", "start": "", "end": "",
         "budget": 0.0, "pause": 0.0, "limit": 0,
         "source_check": False, "sample": None, "compare_symbols": ""}
    i = 0
    while i < len(argv):
        x = argv[i]
        if x == "--dry-run":
            a["dry_run"] = True
        elif x == "--source-check":
            a["source_check"] = True
        elif x in ("--symbols", "--datasets", "--start", "--end", "--budget", "--pause",
                   "--limit", "--sample", "--compare-symbols"):
            v = argv[i + 1] if i + 1 < len(argv) else ""
            a[x[2:].replace("-", "_")] = v
            i += 1
        i += 1
    return a


def _symbols_from_db(con) -> list:
    """本库在役符号（`symbol_meta` = REST 口径的 USDT 永续白名单）。"""
    try:
        return [r[0] for r in con.execute(
            "SELECT symbol FROM symbol_meta ORDER BY symbol").fetchall()]
    except Exception as e:                                                # noqa: BLE001
        log(f"bad_args: 读 symbol_meta 失败（{e}）—— 请显式给 --symbols")
        return []


def _onboard_map(con) -> dict:
    try:
        return {r[0]: r[1] for r in con.execute(
            "SELECT symbol, try_cast(onboard_date AS TIMESTAMP) FROM symbol_meta").fetchall()}
    except Exception:                                                     # noqa: BLE001
        return {}


def main(argv: list) -> int:
    global JSON_MODE, VERIFY
    JSON_MODE = "--json" in argv
    a = parse_args(argv)
    if "--self-test" in argv:
        return self_test()

    try:
        datasets = tuple(d.strip() for d in a["datasets"].split(",") if d.strip()) or ALL_DATASETS
    except Exception:                                                     # noqa: BLE001
        datasets = ALL_DATASETS
    for d in datasets:
        if d not in ALL_DATASETS:
            log(f"bad_args: 未知数据集 {d!r}（可用 {'/'.join(ALL_DATASETS)}）")
            return 2

    today = _utcnow().date()
    # 「上一个**完整**月」= 今天所在月的月初 − 1 天（月度文件下个月第一个周一才发布）
    last_full_month = parse_month(parse_month(today) - timedelta(days=1))
    try:
        m_start = (parse_day(a["start"]) if a["start"]
                   else today - timedelta(days=DEFAULT_METRICS_DAYS + TAIL_LAG_DAYS - 1))
        m_end = parse_day(a["end"]) if a["end"] else today
        f_start = (month_of(a["start"]) if a["start"]
                   else months_back(last_full_month, DEFAULT_FUNDING_MONTHS - 1))
        f_end = month_of(a["end"]) if a["end"] else last_full_month
    except ValueError as ex:
        log(f"bad_args: {ex}")
        return 2
    if m_end < m_start:
        log(f"bad_args: metrics 窗口为空（start {m_start} > end {m_end}）")
        return 2

    try:
        limit = int(a["limit"] or 0)
    except ValueError:
        log("bad_args: --limit 必须是整数")
        return 2

    http = CS.HttpClient(budget_s=float(a["budget"]) or DEFAULT_BUDGET_S,
                         pause=float(a["pause"] or 0.0),
                         raw_domain="")     # 原始层由本模块**直接**写（zip 原样字节）
    con = None
    syms_arg = a["symbols"].strip()
    if a["dry_run"]:
        try:
            con = connect_db(read_only=True)
        except Exception as e:                                            # noqa: BLE001
            log(f"  （dry-run 挂库失败，按无账本估算：{e}）")
    else:
        con = connect_db(read_only=False, create=True)
        ensure_schema(con)

    if syms_arg and syms_arg.lower() != "all":
        try:
            symbols = [norm_symbol(s) for s in syms_arg.split(",") if s.strip()]
        except ValueError as ex:
            log(f"bad_args: {ex}")
            return 2
        skipped_syms: list = []
    else:
        raw_syms = _symbols_from_db(con) if con is not None else []
        if not raw_syms:
            log("bad_args: 无法从 symbol_meta 取标的（也不许静默用空集）")
            return 2
        symbols, skipped_syms = partition_symbols(raw_syms)
        if skipped_syms:
            log(f"⚠️ 跳过 {len(skipped_syms)} 个名字不符白名单的符号（归档 URL/文件名只接受 "
                f"A-Z0-9_）：{skipped_syms[:5]}{' …' if len(skipped_syms) > 5 else ''}"
                f" —— 不是静默跳过：已计入 summary.skipped_symbols；要接它们需先建符号映射（D4）")
    onboard = _onboard_map(con) if con is not None else {}

    # ── D2 模式：账本 ↔ 归档清单对拍（**只读 + 只列举**，不下载、不写库、不写原始层）──────
    # 放在取数之前短路：`--source-check` 是**独立模式**，不与该模块的落地路径混跑
    # （混跑会让"判据跑了没有"变成"看日志才知道"）。
    if a["source_check"]:
        try:
            sample = int(a["sample"]) if a["sample"] not in (None, "") else 10
        except ValueError:
            log("bad_args: --sample 必须是整数")
            return 2
        if sample < 1:
            log("bad_args: --sample 必须 >= 1（0 会退化成「一个符号都不查」而看起来 PASS）")
            return 2
        cmp_syms = [norm_symbol(s) for s in str(a["compare_symbols"]).split(",") if s.strip()]
        rep = source_check(con, http, datasets, symbols, m_start=m_start, m_end=m_end,
                           f_start=f_start, f_end=f_end, today=today, sample=sample,
                           compare_symbols=cmp_syms or None)
        log(f"D2 账本 ↔ 归档清单对拍：{rep['symbols_checked']} 符号 × {len(datasets)} 数据集"
            f"｜窗口 metrics {m_start}~{m_end}｜funding {f_start}~{f_end}")
        for ds, g in rep["by_dataset"].items():
            a2 = rep["datasets"][ds]
            log(f"  [{ds}] 匹配 {g['matched']}｜**归档有/我们无账本 {g['no_ledger']}**"
                f"｜待重取 {g['retry']}｜0 字节 {g['empty']}｜**账本 ok/归档没有 {g['extra']}**"
                f"｜空目录 {g['empty_dir']}｜keys {a2['keys']}/页 {a2['pages']}"
                f"｜mismatch {a2['mismatch']}")
            if a2["no_ledger_sample"]:
                log(f"      未取样本（符号, 单元…）：{a2['no_ledger_sample'][:5]}")
            if a2["extra_sample"]:
                log(f"      🔴 账本 ok 而归档没有：{a2['extra_sample'][:5]}")
        if rep["truncated"]:
            log("  ⚠️ 有列举被页数上限截断 ⇒ 结果**不完整**（判据按不完整处理，不许当'源侧没有'）")
        ok_d2 = (rep["verdict"] == "PASS")
        log(f"D2 结论 {'PASS' if ok_d2 else 'FAIL'}"
            f"（判红只认「归档有 / 我们无账本」与「账本 ok / 归档没有」两类；"
            f"待重取与 0 字节单列计数，**不静默吞**）")
        emit_json(ok_d2, {"mode": "source-check", **rep},
                  code="" if ok_d2 else "archive_ledger_mismatch",
                  msg="" if ok_d2 else "账本与归档清单对不上（见 data.datasets）")
        return 0 if ok_d2 else 1

    log(f"标的 {len(symbols)} 只｜代理={http.proxy or 'direct'}｜预算={http.budget_s:.0f}s"
        f"｜数据集={'/'.join(datasets)}｜原始层={'开' if CS.raw_state()['enabled'] else '⚠️ 关'}")
    summary: dict = {"symbols": len(symbols), "skipped_symbols": skipped_syms,
                     "datasets": {}, "proxy": http.proxy or "direct",
                     "files": 0, "rows": 0, "inserted": 0, "failed": 0, "absent_source": 0,
                     "absent_recent": 0, "deferred": 0, "raw_ok": 0, "raw_bad": 0,
                     "dup_rows": 0, "limit": limit}
    files_left = limit if limit > 0 else None

    if "metrics" in datasets:
        t_ds = time.time()
        agg = _blank_day_stat()
        done = logged_keys(con, DATASET_METRICS, m_start, min(m_end, today), period=METRICS_PERIOD) \
            if con is not None else set()
        days = [d for d in days_desc(max(m_start, METRICS_FLOOR),
                                     min(m_end, today - timedelta(days=TAIL_LAG_DAYS)))] \
            if m_end >= max(m_start, METRICS_FLOOR) else []
        if a["dry_run"]:
            plan = []
            for d in days:
                todo = 0
                for s in symbols:
                    ob = onboard.get(s)
                    if ob is not None and d < (ob.date() if isinstance(ob, datetime) else ob):
                        continue
                    if (s, d) in done:
                        continue
                    todo += 1
                if todo:
                    plan.append({"day": str(d), "symbols_todo": todo})
            log(f"[dry-run] metrics：{len(plan)} 个日有待办（共 {len(days)} 日候选）"
                f"｜最近 3 日 = {plan[:3]}")
            agg = dict(agg, plan_days=len(plan))
        else:
            # 🔴 候选顺序 = **账本新鲜度升序**（最落后/从没取过的先做）：`--limit` 是"预算不够时的
            # 截断"，而字母序每轮都从同一头开始 ⇒ 尾部符号**永远轮不到**（Q9(a) 同形，实测过）。
            # 排在**取数前**算一次（账本一轮内不变）；`done` 仍按 (符号, 日) 逐条跳过（幂等不变）。
            symbols_m = order_symbols_by_ledger(con, "metrics", symbols, lo=m_start,
                                                hi=min(m_end, today)) if con is not None else symbols
            order_note = symbols_m[:3] if symbols_m else []
            log(f"  metrics 按账本水位排序：最落后在前 = {order_note}")
            for d in days:
                todo = []
                for s in symbols_m:
                    ob = onboard.get(s)
                    if ob is not None and d < (ob.date() if isinstance(ob, datetime) else ob):
                        continue
                    if (s, d) in done:
                        continue
                    todo.append(s)
                if files_left is not None:
                    todo, files_left = take_files_left(todo, files_left)
                    if not todo:
                        agg["deferred"] = 1     # 本日整块未跑（额度用尽）
                        agg["limit_reached"] = True
                        log(f"  ⏱ --limit {limit} 已用尽 ⇒ 剩余未跑")
                        break
                if not todo:
                    continue
                st, _ = land_metrics_day(con, http, d, todo, today=today)
                for k in ("ok", "absent_source", "absent_recent", "failed", "deferred",
                          "rows", "files", "dup_rows", "raw_ok", "raw_bad"):
                    agg[k] += st.get(k, 0)
                log(f"  metrics {d}：ok={st['ok']} rows={st['rows']} files={st['files']} "
                    f"absent(源无)={st['absent_source']} absent(近)={st['absent_recent']} "
                    f"failed={st['failed']} deferred={st['deferred']}")
                if files_left is not None:
                    files_left -= st["files"]
                if st["deferred"]:
                    break
        agg["elapsed_s"] = round(time.time() - t_ds, 1)
        summary["datasets"]["metrics"] = agg

    if "funding" in datasets:
        t_ds = time.time()
        agg2 = _blank_day_stat()
        agg2.update({"inserted": 0, "same": 0, "conflict": 0})
        # ⚠️ `--limit` **每个数据集各算一份**（不是全局共享）—— 2026-10-15 自查发现：
        # 全局共享时，前面的数据集会把额度吃光，后面那个**一个文件都不跑**而且
        # 看起来"正常结束"（与本仓刚修过的 CRYPTO-BUDGET-01「头部队饿死后队」同一形状的坑）。
        files_left = limit if limit > 0 else None
        done = logged_keys(con, DATASET_FUNDING, f_start, f_end, period="1M") \
            if con is not None else set()
        months = months_desc(max(f_start, FUNDING_FLOOR),
                             min(f_end, _date(today.year, today.month, 1) - timedelta(days=1)))
        if a["dry_run"]:
            plan = []
            for m in months:
                todo = sum(1 for s in symbols if (s, m) not in done and (
                    onboard.get(s) is None or m >= _date(
                        (onboard[s].date() if isinstance(onboard[s], datetime) else onboard[s]).year,
                        (onboard[s].date() if isinstance(onboard[s], datetime) else onboard[s]).month, 1)))
                if todo:
                    plan.append({"month": str(m)[:7], "symbols_todo": todo})
            log(f"[dry-run] funding：{len(plan)} 个月有待办（共 {len(months)} 月候选）｜{plan[:3]}")
            agg2["plan_months"] = len(plan)
        else:
            # 同 metrics：候选顺序 = 账本水位升序（否则 `--limit` 永远截在同一批字母序靠前的符号）
            symbols_f = order_symbols_by_ledger(con, "funding", symbols, lo=f_start,
                                                hi=f_end) if con is not None else symbols
            log(f"  funding 按账本水位排序：最落后在前 = {symbols_f[:3]}")
            for m in months:
                todo = []
                for s in symbols_f:
                    ob = onboard.get(s)
                    if ob is not None:
                        obd = ob.date() if isinstance(ob, datetime) else ob
                        if m < _date(obd.year, obd.month, 1):
                            continue
                    if (s, m) in done:
                        continue
                    todo.append(s)
                if files_left is not None:
                    todo, files_left = take_files_left(todo, files_left)
                    if not todo:
                        agg2["deferred"] = 1
                        agg2["limit_reached"] = True
                        break
                if not todo:
                    continue
                st, _ = land_funding_month(con, http, m, todo, today=today)
                for k in ("ok", "absent_source", "absent_recent", "failed", "deferred",
                          "rows", "files", "dup_rows", "raw_ok", "raw_bad", "inserted",
                          "same", "conflict"):
                    agg2[k] += st.get(k, 0)
                log(f"  funding {m:%Y-%m}：ok={st['ok']} rows(归档行)={st['rows']} files={st['files']} "
                    f"新增={st.get('inserted', 0)} 已存在={st.get('same', 0)} "
                    f"费率不一致={st.get('conflict', 0)} failed={st['failed']} deferred={st['deferred']}")
                if files_left is not None:
                    files_left -= st["files"]
                if st["deferred"]:
                    break
        agg2["elapsed_s"] = round(time.time() - t_ds, 1)
        summary["datasets"]["funding"] = agg2

    for ds, agg in summary["datasets"].items():
        for k in ("files", "rows", "inserted", "failed", "absent_source", "absent_recent",
                  "deferred", "raw_ok", "raw_bad", "dup_rows"):
            summary[k] += agg.get(k, 0)
    summary["elapsed_s"] = round(time.time() - _t0, 1)
    if con is not None:
        con.close()
    if summary["raw_bad"]:
        log(f"⚠️ 原始层写失败 {summary['raw_bad']} 次（取数未受影响；缺口由门禁「原始层质检」兜）")
    log(f"完成：文件 {summary['files']}｜入库行 {summary['rows']}"
        f"（funding 新增 {summary['inserted']}）｜源侧无(旧) {summary['absent_source']}"
        f"｜源侧暂无(近) {summary['absent_recent']}｜失败 {summary['failed']}"
        f"｜未跑 {summary['deferred']}｜重复行去重 {summary['dup_rows']}｜{summary['elapsed_s']}s")

    if summary["failed"]:
        emit_json(False, summary, code="partial_fail",
                  msg=f"{summary['failed']} 项失败（import_log 已记 fail，重跑自动重做）")
        if summary["rows"]:
            notify_backup()
        return 1
    if summary["deferred"]:
        _limited = any(v.get("limit_reached") for v in summary["datasets"].values())
        emit_json(False, summary, code=("limit_reached" if _limited else "budget_exhausted"),
                  msg=(f"--limit 用尽：{summary['deferred']} 块未跑（下轮续；非失败）" if _limited
                       else f"预算窗口耗尽：{summary['deferred']} 块未跑（下轮续；非失败）"))
        if summary["rows"]:
            notify_backup()
        return 1
    emit_json(True, summary)
    if summary["rows"]:
        notify_backup()
    return 0


if __name__ == "__main__":
    from _cli import guard_argv as _guard
    _guard(_KNOWN_FLAGS, __doc__,
           value_flags=("--symbols", "--datasets", "--start", "--end",
                        "--budget", "--pause", "--limit",
                        "--sample", "--compare-symbols"),
           command=CMD, allow_positional=False)
    sys.exit(_LOG.run(main, sys.argv[1:]))
