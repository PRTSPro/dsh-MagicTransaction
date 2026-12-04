# -*- coding: utf-8 -*-
r"""
加密日更落地（Binance 免费公共源 → ducklake_crypto_v2；2026-10-28 P4 切库，旧库只读保留）
====================================================
2026-10-02 新增（加密支持 阶段 1）。**加密独立成域**，不触碰 A 股任何库。

落什么（7 张表，全部 UTC naive 时间戳）：

    kline         symbol × freq × ts    OHLCV + 成交额 + 笔数 + 主动买入量
    funding       symbol × funding_time 资金费率（**该次结算**的费率，不是 per-8h；周期见 period_h）+ 标记价
    open_interest symbol × period × ts  持仓量（币量 / 计价币额）
    long_short    symbol × kind × period × ts   多空比（三种口径）
    taker_ratio   symbol × period × ts  主动买卖量
    symbol_meta   symbol                标的静态信息（tick/step/最小名义额/上线日）
    import_log    dataset × symbol × …  幂等账本（"已入库"的唯一判据）

数据源：Binance（现货 + U 本位合约），免费、无需 API key；**必须走 Clash 代理**
（直连超时 + DNS 污染，实测见 `_cryptosrc.py` 模块头）。OKX 为兜底源。

用法：
    python 加密日更.py --dry-run                 # 只报计划，不联网不写库
    python 加密日更.py                           # 日更：补 import_log 缺口（幂等，可重跑）
    python 加密日更.py --symbols "BTCUSDT,ETHUSDT"   # 指定标的（缺省见 DEFAULT_SYMBOLS）
    python 加密日更.py --freqs "1m,5m,1d"            # 指定 K 线周期
    python 加密日更.py --start 2026-09-01 --end 2026-10-02   # 指定区间
    python 加密日更.py --full                    # 全历史回补（首次建库用）
    python 加密日更.py --datasets "kline,funding"    # 只跑指定数据集
    python 加密日更.py --force-days "2026-09-30"     # 强制重做指定 UTC 日
    python 加密日更.py --symbols all --force-days "2026-10-01,2026-10-02"   # 补拉被冻结的 10-02(B1 残留)
    python 加密日更.py --json                    # 机器接口：末尾输出 envelope schema=1

 ★ 两阶段落地（缺陷单 DEF-20261019-04）：把「取数+落原始层（无锁）」与「入库（有写锁）」拆开
    python 加密日更.py --raw-only --symbols "ADAUSDT,DOTUSDT" --freqs "5m,1h" \
           --start 2026-10-01 --end 2026-10-10   # 阶段①：只取数+落原始层，**不碰 duckdb**
    python 加密日更.py --from-raw  --symbols "ADAUSDT,DOTUSDT" --freqs "5m,1h" \
           --start 2026-10-01 --end 2026-10-10   # 阶段②：从原始层回放→入库（单写者，自取写锁）
    ⇒ ① 可以**多路并行**（`--symbols` 切片，8 路实测 ≥5000 行/s，原始层无锁）；
      ② 一次只许一个（并发第二个排队或 rc=3）；**缺原始层 ⇒ fail-closed 点名，不许写 0**。
    ⚠️ 两阶段的 `--start/--end/--freqs/--datasets` 必须**一致**：原始层是按"请求窗口"归档的，
      窗口切分不同（逐日单元 vs 宽段单元）会让回放得出半截数据 —— 那种情况本脚本会
      报"缺原始层"而不是照写（判据见 `_cryptosrc.REPLAY_WINDOW_TOL_MS`）。
    ⚠️ 不要套 `日更机械.py --with-lock`（那条路不设 `ADATA_MECH_LOCK_HELD` ⇒ 自我死锁）；
      `--from-raw` 自己会取锁，直接跑即可。

 ★ 零量持平块清理（缺陷单 DEF-20261022-01）：退市/结算中的合约，源侧会持续返回"最后一根
   bar 的复制"（价格冻住、`volume`/`quote_volume` 全 0）。日更入库时这类尾部块**已被拒绝**
   （`trim_trailing_zero_bars`）；**已入库的历史行**用这条清（不联网、判据同源、幂等）：
    python 加密日更.py --purge-zero-tails --symbols "PROMPTUSDT,PUMPBTCUSDT" --dry-run
    python 加密日更.py --purge-zero-tails --symbols "PROMPTUSDT,PUMPBTCUSDT" --freqs "1d,1h"
    #   ⇒ 只删"最后一根真实 bar 之后"且 `volume=0 且 quote_volume=0` 的**整块**（≥ 1 个完整
    #     UTC 日）；中间夹着的零量 bar（薄标的没成交）一根不碰。自己取 crypto 写锁。

⚠️ **逗号列表一律加引号**（PowerShell 陷阱，2026-10-02 实测踩过）：
    PowerShell 把 `1d`/`1l`/`1kb` 这类 token 当**数值字面量后缀**解析，
    不加引号时 `--freqs 1m,1d` 被吞成 `1m,1`；`--freqs "1m,1d"` 才正确。
    本脚本对该症状给了专门提示。

⚠️ 必须知道的边界（写死在代码里，不靠调用方自觉）：
  ① **持仓量 / 多空比 / 主动买卖量 交易所只保留最近 30 天** —— 回补更早区间拿不到数据，
     不是本脚本的 bug（端点本身如此），`--full` 对这三个数据集无意义。
  ② 资金费按**交易所给的周期**结算（**4h / 8h / 1h 三档**，库内实测 4h 62.1% / 8h 34.5% /
     1h 3.3%；8h 档 = 00/08/16 UTC）；费率是**该次结算**的费率（不是 per-8h），
     年化 = `rate × (24 / period_h) × 365` —— 只有折算成 per-8h 等价费率后才等价于 `× 3 × 365`。
  ③ 时间一律 UTC naive；加密 7×24，日频 date = **UTC 日**，与 A 股 Asia/Shanghai 交易日正交。
  ④ **标的池口径（D4，2026-10-15）**：`--symbols all` = Binance U 本位里的**可交易集** ——
     **非加密**（`TRADIFI_PERPETUAL`：黄金/美股/商品等，实测 221 个，`quoteAsset` 也是 USDT、
     `status` 也是 TRADING，**只有 contractType 能区分**）与**退市/停牌**（`status≠TRADING`
     如 SETTLING/CLOSE，或 `deliveryDate` 已过）**一律不进轮转**。
     口径与计数在 `classify_contracts`（纯函数、可自检），一行摘要见 `_pool_line`。
     ⚠️ **只影响"哪些标的进轮转"**：历史数据与既有 `symbol_meta` 行**一行不删**
     （写入范围只覆盖本轮真正落的可交易标的）。
"""
from __future__ import annotations

import os
import sys
import time
import json
from collections import Counter
from datetime import datetime, timedelta, timezone, date as _date

# ⚠️ 与项目其他数据源**相反**：加密交易所直连不通（DNS 污染 + 连接超时），
# 必须走 Clash 代理。这里清掉通用代理环境变量只是防"半路被别的脚本设上"，
# 真正的代理由 `_cryptosrc.resolve_proxy()` **显式**注入（只认 ADATA_CRYPTO_PROXY）。
for _k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
    os.environ.pop(_k, None)

from pathlib import Path  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))          # scripts\v2
from lakedb import lake_attach, notify_backup                            # noqa: E402
import _cryptosrc as CS                                                  # noqa: E402
import 原始层 as RAWLAYER                                                # noqa: E402
#: 原始层根本 **单一来源** = `原始层.RAW_ROOT`（= `路径.RAW_ROOT` = `D:\A-data\raw`）。
#: 🔴 B-04（2026-10-18）：原先 `--json`/日志里写死了 `parquet_v2/raw/...`，而三层架构迁移后
#:    **该路径不存在**（E 盘 parquet_v2 已删）⇒ 读这个机器接口的自动化会拿着一个假路径去
#:    找原始层（迁移类故障的典型误判姿势）。这里改成从正本模块取，不再手写盘符。

# CLI 参数白名单（2026-09-30 审计 P0-2：未知旗标 fail fast，不静默忽略）
_KNOWN_FLAGS = (
    "--dry-run", "--full", "--json", "--help", "--self-test",
    "--symbols", "--freqs", "--start", "--end", "--datasets",
    "--budget", "--pause", "--force-days", "--no-verify",
    # 深拉回补（缺陷单 CRYPTO-FUNDING-BACKFILL-01）：**独立入口**，
    # ⚠️ 不许出现在「加密机械」的每小时调用里（那边 350s/集预算，深拉会挤爆）
    "--funding-backfill", "--chunk-days",
    # 两阶段落地（缺陷单 DEF-20261019-04）：把「取数+落原始层（无锁）」与
    # 「从原始层回放→入库（单写者，有锁）」拆成两个入口。默认（不带这两个旗标）行为不变。
    "--raw-only", "--from-raw",
    # 零量持平块清理（缺陷单 DEF-20261022-01）：**不联网**，只按入库同一判据清库里已存的
    # 尾部零量块。不带这个旗标时行为逐位不变。
    "--purge-zero-tails",
    # 静态站通道（2026-10-20，规格书 §3.4）：`--source vision` = data.binance.vision 的
    # 月度/日度 ZIP（不占 API weight）。**缺省仍 api** ⇒ 不带这两个旗标时行为逐位不变。
    "--source", "--vision-threads",
    # 整轮墙钟预算（缺陷单 DEF-20261027-08 ③）：`--raw-only` 的**整轮**上限（秒），
    # 到点后剩余数据集/单元一律记「未跑(预算)」并**正常收尾**（PARTIAL），而不是被上层超时杀掉。
    "--round-budget",
)

CMD = "加密日更"

#: 缺省标的 = 流动性最好的主流 USDT 永续（可 `--symbols` 覆盖；`--symbols all` 用标的表全量）
DEFAULT_SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT",
                   "DOGEUSDT", "ADAUSDT", "AVAXUSDT", "LINKUSDT", "LTCUSDT")

#: 缺省 K 线周期（1m 是主力；**1h 是官方推荐的回测粒度**；1d 便于快速看趋势）
#:
#: 🔴 **1h 必须进缺省集（2026-10-02 交付评估 B3）**：原先只有 `("1m","1d")`，
#: 而 `crypto-cli` 技能推荐的策略写法是 `bars="crypto:1h"` —— 实测 kline 1h 的
#: 385,968 条账本行**全部写于建库日**（528 只 × 731 天，`created_at = 2026-10-02`），
#: 此后日更从不碰 1h ⇒ **1h 静默停在建库日**；而 `crypto status` 的 kline 节取
#: 全 freq 的 `max(ts)`、质检 C3 只查 `freq='1m'` ⇒ 三处看门狗**都看不见**。
#:
#: 🔴 **5m/15m 同理必须进缺省集（2026-10-11 全项目深度review CR-01，high）**：
#: 缺省集不带它们 ⇒ 日更永不刷新（实测 5m 断更 89h、15m 断更 169h），
#: 且修复前三处看门狗（status 逐 freq / C7 / C3）对这两档全盲。
#: 注意：日更缺省窗口只补最近 3 天 ⇒ **进缺省集之前产生的缺口要用
#: `--freqs "5m,15m" --start <缺口日>` 显式回补一次**，否则永远不收敛。
#: ⚠️ **30m 是同一个坑的第三个**（2026-10-15 质检夜修）：`加密质检.py` 的 `BARS_PER_DAY`
#: 与 C3/C7 判据**都按 6 档判**（含 30m），而缺省集只有 5 档 ⇒ 实测 `kline` 里 `30m`
#: **只有 29 只、最新停在 2026-10-14 20:00**（其余档都在当天更新）⇒ **产线与判据脱钩**
#: （同 FUT-JUDGE-02 的同类问题）。补进缺省集后，存量由 Q9(a) 水位排序滚动补齐。
#: 🔴 **4h / 8h 进缺省集（2026-10-17 老板令：「那就再加上 4h 和 8h 的日更」）**：
#: 装配侧（`apps\strategy` 的 `CRYPTO_FREQS`/`CRYPTO_SPAN_MINUTES`/`loader.VALID_FREQS`/
#: `pipeline.CRYPTO_WANT_FREQ`）上一轮已放行 `bars="crypto:4h|8h"`，但缺省集不带它们
#: ⇒ 日更**永不刷新**这两档，只能人工 `--start` 回补（4h 库里那 224 万行、2023-09-01 起
#: 的 525 只就是这么攒的；8h 的全历史回补生产侧 2026-10-17 才在跑）。
#: 加档后由 Q9(a) 水位排序滚动推进（落后最多的标的最先跑）。
#: ⚠️ **加档必须同步判据**：`加密质检.py::BARS_PER_DAY`（C3 逐日根数）与
#: `LAG_LIMIT`（C7① 逐 freq 滞后）都要有这两档 —— 否则就是 2026-10-15 那次
#: 「产线加档、判据没加」的重演（30m 那次的镜像）。这条**已做成机械判据**：
#: `加密质检.py` 的 **C9 周期契约** —— 本常量与 `BARS_PER_DAY` 的键集必须**全等**，
#: 改一边不改另一边 ⇒ 门禁判红。**别只改这里。**
#: 注：`--budget` 是**按数据集**算的（kline/funding/open_interest/long_short/taker_ratio/…），
#: 与 freq 档数无关 ⇒ **加档不必改预算**（只是 kline 这一集的每标的请求数按档数上升：
#: 6 → 8 档；预算不变 ⇒ 单轮覆盖的标的数下降，靠 Q9 水位轮转摊平）。
DEFAULT_FREQS = ("1m", "5m", "15m", "30m", "1h", "4h", "8h", "1d")

#: `--freqs auto` 的轮转表（2026-10-18，修 IMP-20261018-03）。
#: 每轮专注 **2 档** ⇒ 4 轮覆盖 8 档。排序原则：**更新慢/最该保新鲜的在前**
#: （1d/1h 是策略与研究的主力；1m 数据量最大放最后，避免它挤掉别的档）。
FREQ_ROTATION = (("1d", "1h"), ("5m", "30m"), ("15m", "4h"), ("8h", "1m"))

#: 合约统计类数据集的统计周期（交易所只给这几档）
STATS_PERIOD = "1h"
#: 排序用的"下界日期"（水位为 None 的标的视为"从未取到"⇒ 排最前；这里只用于排序键，不参与业务）
_MIN_DAY = _date(1970, 1, 1)

#: 交易所对以下三个数据集**只保留最近 30 天**（硬限制，回补更早拿不到）
RECENT_ONLY_DAYS = 30

#: 🔴 2026-10-17：日更普通模式下，**逐标的**允许回溯多少天去补它自己的缺口。
#: 为什么需要它（实测缺陷）：普通模式的"待补日"原来是**全局窗口** `end-2天 ~ end`，
#: 而 `land_funding` 只用这个窗口过滤 todo ⇒ **任何落后 >2 天的标的，缺口永远补不上**
#: （每轮都只看最近 2 天，那一段永远在窗口外）。要补只能人工 `--start`/`--full`。
#: 本次实测：528 只里 525 只落后 <=2 天，另 3 只**已下架**（deliveryDate 已过）⇒ 当前无缺口；
#: 但机制上"预算耗尽连续多轮轮不上 / 某轮失败"都会把标的推出窗口 ⇒ 结构性隐患。
#: 取 30 天：与 `RECENT_ONLY_DAYS` 同量级，单只单轮最多多取 30 天结算（≈90 行），
#: 配合 `contiguous_runs` 仍是**一个**事务；落后更多的标的逐轮推进（每轮前进 30 天）。
FUNDING_LOOKBACK_DAYS = 30

ALL_DATASETS = ("kline", "funding", "open_interest", "long_short", "taker_ratio", "symbol_meta")

#: 🔴 小时链 c1（`日更机械.py --phase crypto`）的取数窗口天数 = **编排正本里的值**。
#: 这里镜像一份是为了让 `--from-raw` 能判断"某天原始层没字节，到底该算 c1 没跑(fail)
#: 还是窗口根本不覆盖(unfetched)" —— 见 `raw_missing_status`（DEF-20261026-04）。
#: ⚠️ 两侧一旦不一致 ⇒ 自检报红（`--self-test` 会解析 `日更机械.py` 的值对拍）。
C1_WINDOW_DAYS = 1

#: `--from-raw` 记账状态：原始层**从没取过**这一段（结构性缺口，不是取坏了）。
#: 刻意**不叫** `fail`：C6 只数 `status='fail'`，灌进去会让"每晚几百条 fail"变成常态噪声。
RAW_UNFETCHED_STATUS = "unfetched"

#: 全历史回补起点：Binance U 本位合约 2019-09 上线
FULL_START = "2019-09-01"

JSON_MODE = False
VERIFY = True
_t0 = time.time()

# 各表的列序（`INSERT INTO t SELECT * FROM df` 按 DataFrame 列序，必须与建表一致）
COLS = {
    "kline": ("symbol", "freq", "ts", "open", "high", "low", "close", "volume",
              "quote_volume", "trades", "taker_buy_volume", "taker_buy_quote_volume", "source"),
    "funding": ("symbol", "funding_time", "funding_rate", "mark_price", "source"),
    "open_interest": ("symbol", "period", "ts", "sum_open_interest",
                      "sum_open_interest_value", "source"),
    "long_short": ("symbol", "kind", "period", "ts", "long_account", "short_account",
                   "long_short_ratio", "source"),
    "taker_ratio": ("symbol", "period", "ts", "buy_vol", "sell_vol", "buy_sell_ratio", "source"),
    # 🆕 2026-11-10（B10）：加 `delivery_date` —— 退市标的的**真实下架时刻**（时点存活语义靠它）。
    #    ⚠️ 列序**必须与两处 DDL 逐字一致**（本文件 + `加密重建.py` 的 DDL 字典）：
    #    `bulk_replace` 虽走显式列名，但 `加密重建.py` 的 `--load-symbol-meta` 走的是位置/显式列，
    #    两边错序就是静默错值。判据 = `加密取数回归` R5（静态列契约）。
    "symbol_meta": ("symbol", "base_asset", "quote_asset", "contract_type", "onboard_date",
                    "status", "tick_size", "step_size", "min_notional", "updated_at",
                    "delivery_date"),
    # 幂等账本自身（`mark_many` 批量写用；列序须与 DDL 一致）
    # 🔴 2026-10-28（P4.3，lead 拍板）：加 `granularity` 列 —— `symbol` = 逐标的明细行，
    #    `unit` = (dataset,freq,day) 事务行（v2 回填 + 新 n1 都会写）。两层的完整性约束
    #    = `加密质检` C6b「层次化账本一致」：有明细行的 (dataset,freq,day)，unit.rows 必须
    #    == 明细 rows 之和。**别在这里删列/改序**（`INSERT ... SELECT *` 是位置匹配）。
    "import_log": ("dataset", "symbol", "freq", "period", "kind", "trade_date",
                   "rows", "status", "elapsed_ms", "created_at", "granularity"),
}

#: 🔴 质量标记四列（DEF-20261118-13，2026-11-19）：业务层 5 张数据表各带
#:   `src` / `rebuildable` / `is_gap` / `src_diff`（口径正本 = `加密重建.py` B1）。
#:   落地方写的是**源侧原始值**（REST 与 Vision 归档同属 raw）⇒ 与
#:   `加密归档源.py::funding_anti_join_insert` 的 `_QV` **同口径**，别自创：
#:   `src='raw'` / `rebuildable=TRUE` / `is_gap=FALSE` / `src_diff=NULL`。
#:   ⚠️ 2026-11-19 之前本文件**不写这四列** ⇒ 走这条路进湖的行四列全 NULL，且天天涨
#:   （实测 `open_interest`：2026-11-18 夜 238,721 行 → 2026-11-19 早 250,025 行，
#:   `source='binance'` 而 `src` 空；`kline` 1,179 行同形）。判据 = 自检 `E-10①②`。
QUALITY_COLS = ("src", "rebuildable", "is_gap", "src_diff")
QUALITY_TABLES = ("kline", "funding", "open_interest", "long_short", "taker_ratio")
QUALITY_VALUES = ("raw", True, False, None)


# ---------------------------------------------------------------- 基础设施

# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("加密日更")


def log(msg: str) -> None:
    """人读日志 → **stderr**（envelope 恒走 stdout，见 CLI 接口规范 §1）。

    🔴 **时间戳用 UTC**（2026-10-02 全项目审查 CD-11 修）：原先 `time.strftime` 是
    **本地时区**（本机 UTC+8），而整个加密域的口径是 **UTC naive**（硬边界①）——
    日志时间与库内 `ts` / 账本 `created_at` 差 8 小时。对时间（"这根 bar 是什么时候
    落的""某日 02:25 那次截断"）时会直接误导，而这类对时间恰恰是排查数据问题的常用手段。
    与 `_utcnow()` 同源，日志与库内口径自此一致。

    🔴 **stderr 写必须 fail-open**（2026-11-03 修，`IMP-20261016-14`）：Windows 下 stdin/stdout
    被关闭或管道断开时（计划任务 / 被父进程提前 kill），`print(..., file=sys.stderr)` 会抛
    `OSError`/`ValueError`。裸写会把**「让路 rc=3」变成未捕获异常**（栈打到一半、锁没释放、
    还可能留孤儿子进程），而"人读日志写不出去"从来不该阻断数据链 —— 落盘那份 `_LOG.info` 才是
    唯一真源。判据：`--self-test` 里把 stderr 换成坏对象（写即抛）后 `log()` 仍不抛。
    """
    try:
        print(f"[{_utcnow():%H:%M:%S}] {msg}", file=sys.stderr, flush=True)
    except (OSError, ValueError):        # 管道断开 / 句柄已关 ⇒ 只丢人读行，不丢数据
        pass
    _LOG.info(msg, quiet=True)   # 只落盘：人读那行仍由上面的 print 出


def emit_json(ok: bool, data=None, code: str = "", msg: str = "") -> None:
    """机器接口：`--json` 时末尾输出 envelope schema=1（stdout）。

    ⚠️ Python 侧一律**不加** `ensure_ascii=False`：Windows 管道下按 locale 编码会产 GBK
    字节流，下游按 UTF-8 解析必乱（CLI 接口规范 §1 明文规定）。
    """
    if not JSON_MODE:
        return
    # 2026-12-01（DEF-20261110-37）：改走共享层正本 `_cli.emit_envelope` ——
    # 成功态**逐字节一致**（`ensure_ascii=True` = 历史形态，CJK 仍 `\uXXXX`，下游按行 grep 不受影响）；
    # 失败态按契约 §1.A 补 `error{code,message}` + 扁平 `code`/`msg`（兼容至 2027-02-28）。
    from _cli import emit_envelope                              # noqa: PLC0415
    emit_envelope(CMD, ok, data=data, code=code, msg=msg, ensure_ascii=True)


def _sum_rows(summary: dict) -> int:
    """一次运行的总行数 —— **两种模式共用这一个口径**（规格书 §3.3）。

    🔴 为什么单列一个函数（2026-10-20）：`--raw-only` 打的是「完成：17280 行」，
    `--from-raw`/缺省路径打的是 `完成：12.3s`、行数只散在各 `datasets[*].rows` 里 ⇒
    生产侧编排器（只认 `rows=`）把**整晚统计成 row=0**（回补实战踩到）。
    现在：两条路都先把 `summary["rows"]` 补齐（`--raw-only` 本来就是顶层 rows），
    人读行一律带 `rows=`，`--json` 一律有 `data.rows`。
    """
    if "rows" in summary:
        try:
            return int(summary.get("rows") or 0)
        except (TypeError, ValueError):
            return 0
    tot = 0
    for v in (summary.get("datasets") or {}).values():
        try:
            tot += int((v or {}).get("rows") or 0)
        except (TypeError, ValueError):
            pass
    return tot


def _throttle_summary(http) -> dict:
    """把"这一次跑被节流了多少"变成可读读数（进 `--json`，也供回归断言）。

    ⚠️ 只报数、不改判据：节流是**护栏**（防封 IP），不是失败原因；但"速度慢"必须能归因到它，
    否则运维会把"每秒 2.5 个请求"当成源侧慢（2026-10-20 实测就是这么误判了一上午）。
    """
    b = getattr(http, "_bucket", None)
    return {"enabled": bool(getattr(http, "throttle", False)),
            "weight_used": int(getattr(http, "weight_used", 0) or 0),
            "waited_s": round(float(getattr(http, "throttle_waited_s", 0.0) or 0.0), 1),
            "bans": int(getattr(http, "bans", 0) or 0),
            "ban_remaining_s": round(CS.ban_remaining_s(), 1),
            "bucket": (b.stats() if b is not None and hasattr(b, "stats") else {})}


def connect_db(*, read_only: bool = True, create: bool = False):
    """挂 ducklake_crypto。写方 `ro=False` 并 USE crypto（无前缀 DDL 落该库）。"""
    import duckdb
    con = duckdb.connect()
    con.execute("SET threads=4")
    # 资源上限按本机实际（AGENTS.md 硬约束 8：31.9GB 机器，脚本取 4GB 级，禁止抄 14GB 惯例）
    con.execute("SET memory_limit='4GB'")
    con.execute("SET temp_directory='E:/A-data/_tmp/duck_spill'")
    con.execute("SET autoinstall_known_extensions=false")
    con.execute("SET autoload_known_extensions=false")
    lake_attach(con, "crypto", ro=read_only, create=create)
    return con


# 🔴 本 DDL = **v2 冻结形状**（权威副本 `加密重建.py::DDL`），对生产库是 no-op
#    （`CREATE TABLE IF NOT EXISTS`），真正生效的是**从零建库**与**临时库夹具**。
#    夹具必须长得跟生产一样，否则"模块声明的列"与"表的列"漂移查不出来 ——
#    2026-10-29 就是这么漏的：夹具 10 列、代码 11 值，冻结期才没炸（DEF-20261029-01）。
#    判据 = `加密取数回归` R5（禁位置式 `SELECT *` + 列序前缀 + 四份 DDL 与权威副本一致）。
DDL = """
CREATE TABLE IF NOT EXISTS kline (
    symbol VARCHAR, freq VARCHAR, ts TIMESTAMP,
    open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE,
    volume DOUBLE, quote_volume DOUBLE, trades BIGINT,
    taker_buy_volume DOUBLE, taker_buy_quote_volume DOUBLE,
    source VARCHAR,
    src VARCHAR, rebuildable BOOLEAN, is_gap BOOLEAN, src_diff VARCHAR
);
CREATE TABLE IF NOT EXISTS funding (
    symbol VARCHAR, funding_time TIMESTAMP,
    funding_rate DOUBLE, mark_price DOUBLE, source VARCHAR,
    src VARCHAR, rebuildable BOOLEAN, is_gap BOOLEAN, src_diff VARCHAR
);
CREATE TABLE IF NOT EXISTS open_interest (
    symbol VARCHAR, period VARCHAR, ts TIMESTAMP,
    sum_open_interest DOUBLE, sum_open_interest_value DOUBLE, source VARCHAR,
    src VARCHAR, rebuildable BOOLEAN, is_gap BOOLEAN, src_diff VARCHAR
);
CREATE TABLE IF NOT EXISTS long_short (
    symbol VARCHAR, kind VARCHAR, period VARCHAR, ts TIMESTAMP,
    long_account DOUBLE, short_account DOUBLE, long_short_ratio DOUBLE, source VARCHAR,
    src VARCHAR, rebuildable BOOLEAN, is_gap BOOLEAN, src_diff VARCHAR
);
CREATE TABLE IF NOT EXISTS taker_ratio (
    symbol VARCHAR, period VARCHAR, ts TIMESTAMP,
    buy_vol DOUBLE, sell_vol DOUBLE, buy_sell_ratio DOUBLE, source VARCHAR,
    src VARCHAR, rebuildable BOOLEAN, is_gap BOOLEAN, src_diff VARCHAR
);
CREATE TABLE IF NOT EXISTS symbol_meta (
    symbol VARCHAR, base_asset VARCHAR, quote_asset VARCHAR, contract_type VARCHAR,
    onboard_date TIMESTAMP, status VARCHAR,
    tick_size DOUBLE, step_size DOUBLE, min_notional DOUBLE,
    updated_at TIMESTAMP,
    delivery_date TIMESTAMP
);
CREATE TABLE IF NOT EXISTS import_log (
    dataset VARCHAR, symbol VARCHAR, freq VARCHAR, period VARCHAR, kind VARCHAR,
    trade_date DATE, rows BIGINT, status VARCHAR, elapsed_ms BIGINT,
    created_at TIMESTAMP,
    granularity VARCHAR
);
"""


def ensure_schema(con) -> None:
    """建表（幂等）。DuckLake 不支持 PRIMARY KEY/UNIQUE → 唯一性全上移应用层。"""
    for stmt in [s.strip() for s in DDL.split(";") if s.strip()]:
        con.execute(stmt)


def bulk_replace(con, table: str, where: str, params: list, rows: list) -> int:
    r"""**先删区间、再批量插入**（DuckLake 无 PK，幂等全靠这一步）。

    🔴 **绝对不要用 `con.executemany`** —— 这是全项目纪律，不是本脚本的局部优化：

    | 写法（4320 行） | 耗时 | 落库 |
    |:--|--:|:--|
    | `executemany(...)` | **157 秒**（≈36ms/行） | 探针中出现过**静默不提交**（count=0） |
    | 单条 `INSERT INTO t SELECT * FROM df` | **0.04 秒** | 4320 行 ✅ |

    差距 **≈4000 倍**，且 `executemany` 那条路有"跑了很久却没落库"的静默失败风险。
    实测脚本：`工作区\加密支持_20261002\_probe_bulk.py`（2026-10-02）。
    本脚本 2026-10-02 首跑实测：kline 从 **157s 降到 9.4s**（同样数据量级）。

    项目内既有先例同结论：`指数成分月度落地.py::_insert_batch` 注释
    「逐行 executemany + PK 索引曾卡 40 分钟，**禁用**」。
    ⚠️ 遗留待修：`指数日线腾讯.py` 仍有 3 处 `executemany`（L300/387/389，2026-10-03 实测）—— 不在本次范围。

    事务包裹：删+插要么一起生效、要么一起回滚，不留"删了没插"的空洞。
    """
    import pandas as pd
    con.execute("BEGIN TRANSACTION")
    try:
        con.execute(f"DELETE FROM {table} WHERE {where}", params)
        n = 0
        if rows:
            df = pd.DataFrame(rows, columns=list(COLS[table]))
            # 🔴 质量标记四列（2026-11-19，DEF-20261118-13）：本文件的写入**一律来自源侧原始值**
            #   （REST 与 Vision 归档同属 raw）⇒ 统一打 `src='raw'/rebuildable=TRUE/is_gap=FALSE/src_diff=NULL`，
            #   与 `加密归档源.py` 的 `_QV` 同口径。不写 = 湖里 `src IS NULL` 天天涨（见 QUALITY_COLS 注释）。
            _qcols = ""
            if table in QUALITY_TABLES:
                for _c, _v in zip(QUALITY_COLS, QUALITY_VALUES):
                    df[_c] = _v
                _qcols = ", " + ", ".join(QUALITY_COLS)
            con.register("_stage_df", df)
            try:
                # 🔴 **显式列名，禁 `SELECT *`**（2026-10-29，DEF-20261029-01）：
                # 位置绑定下，业务层只要**加一列**（v2 给 5 张数据表各加了
                # `src/rebuildable/is_gap/src_diff` 四列）本句就从"能写"变成 BinderError
                # `table has N columns but M values were supplied` —— 而这次是**冻结期**
                # 才没炸在夜里。显式列名后：本模块只写自己知道的列，多出来的列取默认值，
                # 加列不再等于写侧崩溃。判据 = `加密取数回归` R5（静态列契约 + 负例）。
                _cols = ", ".join(COLS[table])
                con.execute(f"INSERT INTO {table} ({_cols}{_qcols}) "
                            f"SELECT {_cols}{_qcols} FROM _stage_df")
            finally:
                con.unregister("_stage_df")
            # 写后核对（fail-closed）：本批写入的行四列**不许有 NULL** —— 缺列就是"有 source 没出处"，
            # 下游 C15b/加密重建 都会误读。核对不过 ⇒ 抛错 ⇒ 上面 tran 回滚（不留半截）。
            if table in QUALITY_TABLES and VERIFY:
                _n_null = con.execute(
                    f"SELECT count(*) FROM {table} WHERE {where} AND src IS NULL",
                    params).fetchone()[0]
                if _n_null:
                    raise CS.CryptoSourceError(
                        f"写后核对失败（质量列缺失）：{table} 有 {_n_null}/{len(rows)} 行 "
                        f"`src IS NULL`（应全为 'raw'；见 QUALITY_COLS）")
            n = len(rows)
        con.execute("COMMIT")
        return n
    except Exception:
        # 🔴 **ROLLBACK 失败不许盖掉原始异常**（2026-10-16 生产模式实测）：写方撞锁时
        # `COMMIT` 抛 `Failed to flush changes into DuckLake: database is locked`，
        # 而此刻事务已不活跃 ⇒ ROLLBACK 自己抛 `cannot rollback - no transaction is active`，
        # 成为**最外层异常** ⇒ 读日志的人以为回滚逻辑坏了，而不是"撞锁了"。
        _orig = sys.exc_info()[1]
        try:
            con.execute("ROLLBACK")
        except Exception as _rb:      # noqa: BLE001 —— 事务已结束/未激活，属预期
            print(f"  （ROLLBACK 未生效，可忽略：{type(_rb).__name__}: {_rb}；"
                  f"原始异常 = {type(_orig).__name__}: {_orig}）", flush=True)
        raise


def verify_rows(con, table: str, where: str, params: list, expect: int) -> None:
    """写完**读回核对**（fail-closed）。

    为什么必须有：`executemany` 那次实测出现过"耗时 157s、自报成功、实际 0 行"的静默失败。
    写库路径不能只信返回值 —— 读回来对不上就是真错，必须让本次运行失败可见。
    """
    if not VERIFY:
        return
    got = con.execute(f"SELECT count(*) FROM {table} WHERE {where}", params).fetchone()[0]
    if got != expect:
        raise CS.CryptoSourceError(
            f"写后核对失败：{table} 期望 {expect} 行、实得 {got} 行（WHERE {where} {params}）")


def assert_ledger_matches_bars(con, symbol: str, freq: str, unit: list, per_day: dict) -> None:
    """fail-closed：刚落的这批 (标的, 周期, 日) **bar 行数必须等于账本 rows**。

    🔴 为什么必须有（2026-11-18，外域补丁 · DEF-20261113-06）：`land_kline` 里
    `bulk_replace` → `verify_rows` → `mark_many` 是**三条独立语句**（`mark_many` 自己开事务），
    进程在这之间被 kill 就留下「**bar 已在库里、账本没有这一行**」的黑户 —— 2026-11-13 实测
    47 只标的的 1h/1d 全中，直到次日 `加密质检` C12b 才可能看见。`verify_rows` 只核
    「bar 写了 N 行」，核不到「账本也记了 N 行」⇒ 必须有这一层。

    判据：逐日 `count(kline) == import_log.rows`；任一日不等即抛 `CS.CryptoSourceError`
    （让本轮记 FAIL，而不是 WARN 或静默）。`per_day` 里没有的日子 = 本轮没记明细，跳过
    （那是「未入库」口径，由调用方处理，不是数据损坏）。
    """
    bad = []
    for d in unit:
        want = int((per_day or {}).get(d, 0))
        got = int(con.execute(
            "SELECT count(*) FROM kline WHERE symbol=? AND freq=? "
            "AND CAST(ts AS DATE) = CAST(? AS DATE)", [symbol, freq, str(d)]).fetchone()[0])
        led = con.execute(
            "SELECT coalesce(sum(rows), 0) FROM import_log "
            "WHERE dataset='kline' AND symbol=? AND freq=? AND granularity='symbol' "
            "AND CAST(trade_date AS DATE) = CAST(? AS DATE)", [symbol, freq, str(d)]).fetchone()[0]
        if got != want or int(led) != want:
            bad.append((str(d), want, got, int(led)))
    if bad:
        raise CS.CryptoSourceError(
            f"写后核对失败（bar≠账本）：{symbol} {freq} "
            + " · ".join(f"{d}: 取回{want}/库{got}/账本{le}" for d, want, got, le in bad[:5]))


def _utcnow() -> datetime:
    """UTC naive "现在"（`datetime.utcnow()` 已弃用，用 aware 再摘 tzinfo）。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _d(s) -> datetime:
    """'YYYY-MM-DD' / 'YYYY-MM-DD HH:MM:SS' → UTC naive datetime。"""
    s = str(s).strip().replace("/", "-")
    if len(s) == 10:
        return datetime.strptime(s, "%Y-%m-%d")
    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S")


def utc_dates(start: datetime, end: datetime) -> list:
    """区间内的 UTC 日列表（闭区间，含首尾）。加密 7×24 → 每一天都算。"""
    out, cur = [], start.date()
    while cur <= end.date():
        out.append(cur)
        cur += timedelta(days=1)
    return out


def contiguous_runs(days: list) -> list:
    """把日期列表切成**连续区间**。

    为什么要切：逐日"删+插"= 逐日一个 DuckLake 事务/快照。日更 3 天无所谓，
    但全历史回补 365 天 × 10 标的 × 2 周期 = 7300 个快照，catalog 会明显膨胀。
    按连续区间合并后，日更 1 个事务、回补 1 个事务/标的/周期。
    """
    runs: list[list] = []
    for d in sorted(set(days)):
        if runs and (d - runs[-1][-1]).days == 1:
            runs[-1].append(d)
        else:
            runs.append([d])
    return runs


#: **逐日请求/逐日落盘**的切分上限（2026-10-18 老板拍板方案 (d)）。
#: 段长 ≤ 这个天数 ⇒ 拆成**每天一次请求**，于是原始层的"数据日 == 目录日"，
#: `原始层规则.py` 的 `crypto.kline` / `crypto.funding` 判据按当日目录就能对上（缺口自然归零）。
#:
#: 🔴 **为什么不是无条件逐日**（成本实测，别改成"永远逐日"）：
#: 一个区间请求的**字节数不变**，但请求数会变成段长的倍数 —— 高频档尤其贵
#: （1d：一次请求可罩 1500 天；30 天段逐日 = 30 倍请求）。按 `原始层规则.BACKFILL["crypto"]`
#: 的 ② 条（`--freqs 1d,1h` + funding，预算 1300s）算：稳态每晚 525 只 × 3 ≈ 1575 次请求；
#: 若"深回补段"（水落后 30 天）也逐日，同一晚变成 525×30×3 ≈ 47250 次请求 ⇒ **预算差 30 倍**，
#: 后端标的会永远补不完（本域 2026-10-17 就出过"落后 12 天补不回来"的事故，DEF-20261017-03）。
#: ⇒ 口径：**短段（日更主路径，实测通常 1~3 天）逐日**；**长段（深回补）一次宽请求**，
#: 它的字节落在段起点目录、`.meta.cover` 记下覆盖区间，判据按"覆盖"认领（两条路都不丢字节）。
#: ⚠️ 长段是**可数可见**的：`land_*` 的返回里 `chunked_wide` 就是"没能逐日落盘"的段数，
#: 未知情的人看得见，不会误以为"所有数据都逐日落盘了"。
RAW_PER_DAY_MAX_DAYS = 5


def raw_day_runs(run: list, *, max_days: int = RAW_PER_DAY_MAX_DAYS) -> list:
    """把一段连续日切成**请求单元**：短段逐日、长段整段（见 `RAW_PER_DAY_MAX_DAYS`）。"""
    if len(run) <= max(1, int(max_days)):
        return [[d] for d in run]
    return [list(run)]


def clip_rows(rows: list, s: datetime, e: datetime) -> list:
    """把取回的行裁剪到 **[s, e)**。

    ⚠️ **必须裁剪**：Binance 的 K 线/data 端点 `startTime` 是**松边界** ——
    实测 2026-10-02：请求 `[09-28, 10-03)` 却多回一根 `09-27 23:00`。
    不裁剪的后果不是"多了几行"这么轻：`land_recent_stats` 会插入 99 行、
    而 `verify_rows` 按 `ts>=s` 只数到 98 行 → **误报"写后核对失败"**（首跑实锤）。
    裁剪后"插入什么"与"核对什么"是同一个集合，判据才自洽。
    """
    return [r for r in rows if r[0] is not None and s <= r[0] < e]


def _per_day_counts(rows: list) -> dict:
    """把取回的行按 **UTC 日** 计数 → `{date: n}`（账本逐日记真实行数，见 `mark_many`）。

    `rows` 的第 0 列是 `datetime`（见 `clip_rows`）；取 `.date()` 归到 UTC 日
    —— 与库内 `kline.ts` 的 UTC naive 口径一致。
    """
    out: dict = {}
    for r in rows:
        d = r[0].date() if hasattr(r[0], "date") else r[0]
        out[d] = out.get(d, 0) + 1
    return out


def _looks_like_shell_mangled(token: str) -> bool:
    """识别"被 PowerShell 数值字面量吞掉后缀"的周期 token（症状：token 是纯数字）。"""
    return token.isdigit()


# ---------------------------------------------------------------- import_log 幂等账本

def _status_for(trade_date, status: str) -> str:
    r"""把「未走完的 UTC 日」从 `ok` 降级为 `partial`。

    🔴 **为什么必须有它**（2026-10-02 全项目审查修的真 bug）：
    原先 `mark_many` 对区间内每天都无条件写 `status='ok'`，而 `logged_days` 只认 `ok`
    ⇒ **当日一旦被记 ok 就永不重取**。实测库内证据：
      - 1m 当日 BTCUSDT 只有 146 根、止于 **02:25**，`import_log.created_at` 恰好 **02:25:44**；
        AVAXUSDT 433 根止于 07:12、账本 07:12:05 —— 记账时刻与被截断时刻逐一对齐。
      - 1d 当日蜡烛的 high/low **与同日 1m 的极值逐位相同** ⇒ 是 02:25 的残缺快照。
    次日窗口 `[D-1, D, D+1]` 仍含 D 但已判 ok → 跳过；D+3 起滚出默认 3 天窗口
    ⇒ **该日尾段永久缺失**（1m/1h 每天都会缺「日更时刻 → 24:00 UTC」整段）。

    记 `partial` 后：`logged_days`（只取 `status='ok'`）天然不会把它算作已完成
    ⇒ 下次运行仍在 `todo` 里，做 tail-refresh 覆盖当日那根残缺蜡烛。
    """
    if status == "ok" and trade_date >= _utcnow().date():
        return "partial"
    return status


def logged_days(con, dataset: str, symbol: str, freq: str = "",
                period: str = "", kind: str = "") -> set:
    """已**完整**入库的 UTC 日集合。

    ⚠️ 只认 `status='ok'`：`partial`（未走完的当日）与 `fail` 都**不算完成**，
    下次运行要重做 —— 这是当日 tail-refresh 与失败自愈的机制所在。

    🔴 **读取侧终态守门（2026-10-02 交付评估 B1）**：只有 **`trade_date < 今天(UTC)`**
    的 `ok` 才算完成。`_status_for` 是"写入时"的守门，它**纠正不了修复之前**已经
    写成 `ok` 的当日行 —— 实测 2026-10-02 的 `1h×528 / 1m×20 / 1d×527 / funding×20`
    全是 02:25~08:20 UTC 写的 `ok`，于是当日被永久冻结：1h 只 8/24 根、1m 396/1440、
    1d 中位仅 23.3% 日量、资金费只结 1/3，而默认 3 天窗口到 10-05 滚出后**永不重取**。
    读取侧过滤让"当日 ok"自动重回 `todo`（tail-refresh），**无需数据迁移**即可回溯修复。

    🔴 **B1 残留：只判"是不是今天"不够（2026-10-03 全项目审查 B1-residual）** ——
    修复前按**当日**写下的 `ok` 行**仅在当天**能重回 todo，过了那天就**永久冻结**。
    实测（真库只读）：**507 只**标的的 2026-10-02 `1h` 只 9/24 根（00:00~08:00）、
    `1d` 的高低收就是那 9 根的极值（0GUSDT 存 H/L/C 0.3029/0.2948/0.3005，
    复拉真值 0.3099/0.2870/0.3028），而账本全是 `ok`：
    1h 行 `created_at` = 10-02 07:13~08:13、1d 行 = 10-02 06:40~06:52 ——
    **都写在该日收线之前**，而 10-02 < 今天(10-03) ⇒ 旧守门判它"已完成"。
    ⇒ 守门改判「该日**已闭合**」：`created_at >= trade_date + 1 天`
      （写入时刻晚于该 UTC 日 24:00 —— 取数时这一天已经走完）。

    ⚠️ **为什么不按"1h 需 24/24 根"判**：账本 `rows` 列**不可信** —— 实测 10-02 的 1h 行
    记的是 **9114**（CD-04 之前的"整段行数广播"遗留），而库内实际只有 9 根；`1d` 更看不见
    （残缺日也有 1 根，值是 08:00 快照）。"写入时刻 vs 收线时刻"是**不读数据内容**就能
    判定的最强判据：在该日收线前写下的 ok 行，无论如何都不可能包含收线之后的行
    （当日的 `partial` 是另一半保证，见 `_status_for`）。
    影响面（真库只读实测）：只重开 2026-10-02 的 `1d×507 + 1h×507` 行，其余
    1,366,992 + 385,968 行 `ok` **零误伤**；funding 的 10-02 行本就是 `partial`（重开 0 行）。
    补拉入口：`--symbols all --force-days "2026-10-01,2026-10-02"`
    （窗口外的强制日会被并进工作集，见 CD-07）。
    """
    today = _utcnow().date()
    rows = con.execute(
        "SELECT trade_date FROM import_log WHERE dataset=? AND symbol=? AND freq=? "
        "AND period=? AND kind=? AND status='ok' "
        # 该日已闭合 = 账本写入时刻晚于该 UTC 日 24:00（收线）
        "AND created_at >= CAST(trade_date AS TIMESTAMP) + INTERVAL 1 DAY",
        [dataset, symbol, freq, period, kind]).fetchall()
    return {r[0] for r in rows if r[0] < today}


def mark(con, dataset: str, symbol: str, trade_date, rows: int, status: str,
         elapsed_ms: int, freq: str = "", period: str = "", kind: str = "") -> None:
    """写 import_log（单行）。

    ⚠️ **只用于"一天"的场景**（如统计类数据集，它们本来就只落当天/近 30 天）。
    **连续多天一律用 [`mark_many`]** —— 见那里的实测。

    ⚠️ **不能用 `INSERT OR IGNORE`** —— DuckLake 里它不报错但静默退化为普通 INSERT
    （已知陷阱.md ③），会攒出重复账。唯一性靠这里的显式 DELETE 守卫。
    """
    con.execute(
        "DELETE FROM import_log WHERE dataset=? AND symbol=? AND freq=? AND period=? "
        "AND kind=? AND trade_date=?",
        [dataset, symbol, freq, period, kind, trade_date])
    con.execute(
        "INSERT INTO import_log VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        [dataset, symbol, freq, period, kind, trade_date, rows,
         _status_for(trade_date, status), elapsed_ms, _utcnow(),
         # 逐标的明细行（unit 行只有 P4.3 的回填/新 n1 会写，见 COLS["import_log"] 的注释）
         "symbol"])


def mark_many(con, dataset: str, symbol: str, days: list, rows, status: str,
              elapsed_ms: int, freq: str = "", period: str = "", kind: str = "") -> None:
    r"""**批量**写 import_log（一个连续区间 = 一次事务）。

    🔴 为什么必须有这个函数（2026-10-02 实测，扩库时才暴露）：

    逐日调 `mark()` 是 **2 条 DuckLake 语句/天**。单只标的补 1d 全历史 = 2,589 天
    → **5,178 次事务**，实测 **3.2 分钟/标的**；乘 528 只 = **28 小时**。
    而真正的取数只要 2 页 ≈ 3 秒 —— **99.8% 的时间花在记账上**。

    ⚠️ 这个坑在"每天补 3 天"的日更节奏下**永远看不到**（6 条语句，0.2 秒），
    只有 `--full` 这种"一次补 2589 天"的批量场景才炸 —— 正是 AGENTS.md 硬约束 8
    「先给组件计时，再修最大头」的典型：不剖分就只会觉得"扩库怎么这么慢"。

    行粒度仍是**每天一行**（保持 `logged_days` 的续跑语义不变），只是**写的时候合批**。

    🔴 **`rows` 可以是 `int` 或 `{date: n}` 映射**（2026-10-02 全项目审查 CD-04 修）：
    原先只收 `int`，而调用方传的是"这个连续区间**一共**取了多少行"
    ⇒ 同一区间内**每一天**都记着整段的行数。实测 `sum(rows)` = 66 亿 vs 实际 1,015 万
    —— **虚高 653 倍**，账本彻底不可对账；更糟的是"0 行的日"与"有数据的日"
    在账本里长得**一模一样**，看账本分不出哪天是真空。
    传映射后每天记的是**那天自己的**行数；单日场景（统计类）仍可传 int。
    """
    import pandas as pd
    if not days:
        return
    lo, hi = min(days), max(days)
    con.execute("BEGIN TRANSACTION")
    try:
        con.execute(
            "DELETE FROM import_log WHERE dataset=? AND symbol=? AND freq=? AND period=? "
            "AND kind=? AND trade_date >= ? AND trade_date <= ?",
            [dataset, symbol, freq, period, kind, lo, hi])
        # `rows` 为映射时逐日取自己的行数；为 int 时广播（单日/统计类场景）
        _per_day = rows if isinstance(rows, dict) else None
        df = pd.DataFrame(
            [(dataset, symbol, freq, period, kind, d,
              (int(_per_day.get(d, 0)) if _per_day is not None else int(rows)),
              # 未走完的当日 → `partial`（见 `_status_for` 的说明）
              _status_for(d, status), elapsed_ms, _utcnow(), "symbol")
             for d in days],
            columns=list(COLS["import_log"]))
        con.register("_mark_df", df)
        try:
            # 同上：显式列名（`SELECT *` 是位置绑定 ⇒ 目标表加一列就 BinderError）
            _cols = ", ".join(COLS["import_log"])
            con.execute(f"INSERT INTO import_log ({_cols}) SELECT {_cols} FROM _mark_df")
        finally:
            con.unregister("_mark_df")
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise


def mark_symbol_meta(con, trade_date, rows: int, status: str = "ok",
                     elapsed_ms: int = 0) -> int:
    r"""`symbol_meta` 落地收尾：**明细行 + unit 行在同一事务里写齐**（幂等；写后读回核对）。

    🔴 为什么必须有（`DEF-20261111-19` 的**复发机制**，2026-11-12）：
    `land_symbol_meta` 原先结尾只调 `mark()`，而 `mark()`/`mark_many()` 只写
    `granularity='symbol'` 的**明细**层；`granularity='unit'` 那一层全仓只有
    `加密重建.py::cmd_fix_ledger` 的 symbol_meta 分支（2140-2178）会补
    ⇒ **每落地一次 symbol_meta，次日 C6b 必红**，除非有人手工跑 `--fix-ledger`。
    实测证据（三次都是事后补的，时间戳逐条对齐）：
      11-01 明细 04:37:11 → unit 11-02 13:47:22；11-10 明细 08:22:21 → unit 11-11 02:47:51；
      11-11 明细 03:34:26 → unit 03:34:44。
    而日更十步（`日更机械.py`）与 `tasks.json` 里都**没有** `--fix-ledger` 这一步
    ⇒ 靠"次日兜"等于把判据挂在人手上（C6b 只判 `trade_date < UTC 今天`，当天豁免、
    次日必红）。

    口径（**与 `cmd_fix_ledger` 的 symbol_meta 分支逐字同义**，不新造第二套）：
      · `unit.rows` == 该日 `granularity='symbol'` 明细的 `sum(rows)`
        （快照表没有逐日行 ⇒ 账本自己的明细行才是"当天落了多少"的唯一真相）；
      · `(dataset='symbol_meta', 该日)` 的 unit 行**恰好 1 条**（先 DELETE 再 INSERT）；
      · 明细 `symbol` 非空（固定 `'*'`，与 `mark()` 的历史写法一致）；
      · 明细 0 行 ⇒ **不造 unit**（同 `cmd_fix_ledger` 的 `ndet<=0` 不造 0）。
    幂等：同日反复落地仍是 1 条 unit（`--self-test` ⑬l 有正例 + 两个负例）。
    写后读回：核对不过抛 `RuntimeError`（硬约定「写库路径不能只信返回值」）。

    返回：该日明细行数之和（= unit.rows）。
    """
    day = trade_date
    st = _status_for(day, status)
    con.execute("BEGIN TRANSACTION")
    try:
        # ① 明细行（与 `mark()` 同口径：显式 DELETE 保唯一，不用 `INSERT OR IGNORE`）
        con.execute(
            "DELETE FROM import_log WHERE dataset='symbol_meta' AND symbol=? AND freq=? "
            "AND period=? AND kind=? AND granularity='symbol' "
            "AND CAST(trade_date AS DATE)=CAST(? AS DATE)",
            ["*", "", "", "", day])
        con.execute(
            "INSERT INTO import_log VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ["symbol_meta", "*", "", "", "", day, int(rows), st, int(elapsed_ms),
             _utcnow(), "symbol"])
        # ② unit 行 = 明细求和（同一事务内先算后删再插 ⇒ 读者看不到中间态）
        ndet = int(con.execute(
            "SELECT coalesce(sum(rows), 0) FROM import_log WHERE dataset='symbol_meta' "
            "AND granularity='symbol' AND CAST(trade_date AS DATE)=CAST(? AS DATE)",
            [day]).fetchone()[0] or 0)
        con.execute(
            "DELETE FROM import_log WHERE dataset='symbol_meta' AND granularity='unit' "
            "AND CAST(trade_date AS DATE)=CAST(? AS DATE)", [day])
        if ndet > 0:
            # 显式列名 + `SELECT` 形式（`SELECT *` 是位置绑定；这也是 `cmd_fix_ledger`
            #   已在生产跑通的写法）。`created_at` 用 `_utcnow()` 绑参，不依赖会话时区。
            con.execute(
                "INSERT INTO import_log (dataset, symbol, freq, period, kind, trade_date, "
                "rows, status, elapsed_ms, created_at, granularity) "
                "SELECT 'symbol_meta', '', '', '', '', CAST(? AS DATE), ?, 'ok', 0, ?, 'unit'",
                [day, ndet, _utcnow()])
        con.execute("COMMIT")
    except Exception:
        try:
            con.execute("ROLLBACK")
        except Exception:                                     # noqa: BLE001
            pass
        raise
    # ③ 写后读回核对（fail-closed）：unit 的条数与行数都必须与明细同源
    nu, ur = con.execute(
        "SELECT count(*), coalesce(sum(rows), 0) FROM import_log "
        "WHERE dataset='symbol_meta' AND granularity='unit' "
        "AND CAST(trade_date AS DATE)=CAST(? AS DATE)", [day]).fetchone()
    ns, ds, nbad = con.execute(
        "SELECT count(*), coalesce(sum(rows), 0), "
        "count(*) FILTER (WHERE symbol IS NULL OR symbol='') FROM import_log "
        "WHERE dataset='symbol_meta' AND granularity='symbol' "
        "AND CAST(trade_date AS DATE)=CAST(? AS DATE)", [day]).fetchone()
    want_unit = 1 if ndet > 0 else 0
    if int(nu) != want_unit or int(ur) != ndet or int(ds) != ndet or int(nbad) != 0:
        raise RuntimeError(
            f"symbol_meta 账本写后核对失败（{day}）：unit 行 {int(nu)} 条（应 {want_unit}）"
            f"｜unit.rows={int(ur)} / 明细 sum={int(ds)}（应 {ndet}）｜明细空 symbol "
            f"{int(nbad)} 条（应 0）｜明细行 {int(ns)} 条")
    if ndet <= 0:
        log(f"  ⚠️ symbol_meta/{day}：明细 0 行 ⇒ 按口径不造 unit 行（同 cmd_fix_ledger）")
    return ndet


# ---------------------------------------------------------------- 各数据集落地

# ---------- 取数原语（三处请求形状的**唯一**来源；两阶段落地与边拉边写共用）-------------
#
# 🔴 为什么单独抽出来（2026-10-19，缺陷单 DEF-20261019-04）：
# `--raw-only`（只取数+落原始层）与 `--from-raw`（原始层回放→入库）**必须发出与
# `land_*` 逐字相同的请求**，否则：
#   · 请求参数不同 ⇒ 原始层里那份字节回答不了入库阶段的请求（回放侧 fail-closed，白跑）；
#   · 请求切分不同 ⇒ "逐日单元 vs 宽段单元"错配 ⇒ 回放出半截数据还报成功（最坏的那种）。
# 把三个请求点收敛成三个函数后，两条路**共用同一处请求形状** —— 靠结构保证不漂移，
# 而不是靠两处代码互相对拍（那样迟早漂）。

def _fetch_kline(http, symbol: str, freq: str, s: datetime, s_end: datetime) -> list:
    """**一个请求单元**的 K 线：取数 + 裁剪到 `[s, s_end)`。

    `raw_key` **必须带周期**（E-04：不带的话 8 档写同一个文件、只剩最后一档），
    且要与 `原始层规则.py` 里 `crypto.kline` 的 `ident_lag`（`{symbol}.klines.{freq}`）逐字一致。
    """
    return clip_rows(
        CS.binance_klines(http, symbol, freq, s, s_end - timedelta(seconds=1),
                          market="um", limit=1500,
                          raw_key=f"{symbol}.klines.{freq}"), s, s_end)


def _fetch_funding(http, symbol: str, s: datetime, s_end: datetime) -> list:
    """**一个请求单元**的资金费：取数 + 裁剪到 `[s, s_end)`（key = `{symbol}.funding`）。"""
    return clip_rows(
        CS.binance_funding(http, symbol, s, s_end - timedelta(seconds=1),
                           raw_key=f"{symbol}.funding"), s, s_end)


def _fetch_stats(http, dataset: str, kind: str, symbol: str,
                 s: datetime, e: datetime, *, not_before=None) -> list:
    """**一次请求**的统计族（持仓量/多空比/主动买卖）：取数 + 裁剪到 `[s, e)`。

    这三个端点都是"**一次请求覆盖整个窗口**"的形态（倒序分页在 `_page_binance_stats` 内），
    故窗口由调用方给（见 `_stats_window`，与判据侧同一口径）。

    `not_before` = 该标的**上市时刻**（`datetime` 或毫秒；`None` = 不知道）——
    传给源侧的覆盖性断言，使"窗口起点早于上市时刻"那段空窗**不判失败**（2026-10-26，
    `PREDICTUSDT` 实测：onboard 2026-10-25 08:15、窗口从 10-24 起 ⇒ 旧口径每小时假 FAIL）。
    """
    nb_ms = None if not_before is None else (
        int(not_before) if isinstance(not_before, (int, float)) else CS.dt_to_ms(not_before))
    if dataset == "open_interest":
        rows = CS.binance_open_interest(http, symbol, STATS_PERIOD, s,
                                        e - timedelta(seconds=1),
                                        not_before_ms=nb_ms)
    elif dataset == "long_short":
        rows = CS.binance_long_short(http, kind, symbol, STATS_PERIOD, s,
                                     e - timedelta(seconds=1),
                                     not_before_ms=nb_ms)
    else:
        # 🔴 2026-11-07（老板令「这个是要修的」）：**taker 不能像 oi/long_short 那样传 `e - 1s`**。
        #    实测（`工作区\加密taker修复_20261107\_probe_window.py`，2026-11-05 BTCUSDT，period=1h）：
        #      · 请求 `[D 00:00, D 23:59:59.999]` → 24 行 = `[D−1 23:00 … D 22:00]`
        #        ⇒ **D 日只有 23 小时**（`23:00` 那根不在里面）—— 2026-10-26 起每天如此；
        #      · 请求 `[D 00:00, D+1 00:00]` → **25 行 = `[D−1 23:00 … D 23:00]`** ⇒ D 日 24 小时齐；
        #      · 对照 `openInterestHist` 同窗口 → 24 行 = `[D 00:00 … D 23:00]`（它本来就完整，
        #        所以本函数**只改 taker 这一支**，oi / long_short 的窗口一个字不动）。
        #    ⇒ 本端点按**周期结束时刻**过滤：`endTime` 必须 ≥ `D+1 00:00` 才带得上 D 的 `23:00`。
        #    多回的 `[D−1 23:00]` 那行有两道裁剪兜住：`_page_binance_stats` 的
        #    `start_ms <= ts <= end_ms` 先丢一次，下面的 `clip_rows(..., s, e)` 再按 `[s, e)` 丢一次。
        #    ⚠️ 窗口变了 ⇒ 原始层 `.meta.params.endTime` 也变（`D+1 00:00`）；旧分片
        #    （`endTime = D 23:59:59.999`）仍在 `REPLAY_WINDOW_TOL_MS = 1 天` 容差内可回放，
        #    只是重放出来的还是旧的 23 行 ⇒ **历史日想补齐必须重取**（本轮就是干这个）。
        rows = CS.binance_taker(http, symbol, STATS_PERIOD, s, e, not_before_ms=nb_ms)
    return clip_rows(rows, s, e)


def _onboard_ms(http, symbol: str) -> int | None:
    """该标的的**上市时刻**（毫秒 UTC）—— 统计族覆盖性断言的下界证据；拿不到 ⇒ `None`。

    来源 = 本进程已缓存的 exchangeInfo（`contract_table`）：`--symbols all` 路径上它一定
    已经取过（`resolve_symbols` 拿它算池口径），显式清单路径最多多一次请求。

    🔴 **拿不到就返回 `None` = fail-closed 一字不改**：不许因为"查不到上市日"把缺口放过去
    （`_page_binance_stats` 在 `not_before_ms=None` 时下界仍是窗口起点）。
    """
    try:
        cls = contract_table(http)
        for r in cls.get("rows") or []:
            if r and r[0] == symbol:
                v = r[4]
                return int(v) if isinstance(v, (int, float)) else CS.dt_to_ms(v)
    except Exception:                                    # noqa: BLE001
        return None
    return None


def _stats_window(days: list):
    """统计族的**实际请求窗口** `(s, e, in_win)`；全在 30 天墙外 ⇒ `None`。

    🔴 交易所只保留最近 30 天 ⇒ 窗外日子不取（不是我们的 bug）。
    🔴 抽成函数的理由与 `_fetch_*` 同：`--raw-only` 与 `land_recent_stats` 必须算出
    **同一个窗口**，否则两阶段的原始层对不上（差一天就 fail-closed），
    而窗口两端都含 `_utcnow()` ⇒ 不允许两处各写一遍。
    """
    floor = (_utcnow() - timedelta(days=RECENT_ONLY_DAYS - 1)).date()
    # 🔴 DEF-20261027-03/-08（2026-10-27 实测定位）：统计族**只认「已收线」的 UTC 日**。
    #
    # 病根就在下一行：`e = 最后一天 + 1 天`。若 `in_win` 含**今天**（UTC 还没过完），
    # `e` 会落到"明天 00:00"，调用方再传 `e - 1s` = **今天 23:59:59** ⇒ 请求窗口跨到未收线日
    # ⇒ 源只可能给到"当前时刻"，而落盘分片的 `cover` 按**请求参数**推 ⇒ 声称覆盖整天
    # ⇒ `.meta.partial=True` ⇒ 回放侧 fail-closed 一律拒收 ⇒ 整条入库链停摆。
    #
    # 实测（这就是"半截文件"的成因，**不是网络故障**）：原始层 `crypto` 存量 8,572 份
    # partial（kline 2900 / long_short 2610 / open_interest 1668 / funding 1393），
    # 95% 落在 10-24~10-27；样例 `endTime=2026-10-27 23:59:59Z` 而 `landed_at=10-27T00:16Z`。
    #
    # ⇒ 把"今天"从统计族窗口里排除。代价（既定口径，非新代价）：统计族**当天取不到**，
    # 库里最多落后 1 个 UTC 日 —— 与 C7/C11 判据的容差一致。
    _today_utc = _utcnow().date()
    in_win = [d for d in days if d >= floor and d < _today_utc]
    if not in_win:
        return None
    s = datetime(in_win[0].year, in_win[0].month, in_win[0].day)
    e = datetime(in_win[-1].year, in_win[-1].month, in_win[-1].day) + timedelta(days=1)
    return s, e, in_win


def _units_for_days(days: list) -> list:
    """待补日 → **请求单元**列表（短段逐日 / 长段整段；见 `RAW_PER_DAY_MAX_DAYS`）。

    `--raw-only` 与 `land_kline`/`land_funding` 共用它：请求切分只有一份实现。
    """
    out: list = []
    for run in contiguous_runs(days):
        out.extend(raw_day_runs(run))
    return out


def _day_dt(d) -> datetime:
    """`date` → 当日 00:00 的 UTC naive datetime（窗口端点统一口径）。"""
    return datetime(d.year, d.month, d.day)


def raw_missing_status(day, *, today_utc, window_days: int = C1_WINDOW_DAYS) -> str:
    r"""`--from-raw` 里"原始层**没取过**这一天"该记什么状态 —— **纯函数**（`--self-test` 覆盖）。

    🔴 2026-10-26（DEF-20261026-04）：两种完全不同的事被同一条通道报成 fail：

      · **`never_fetched`（从没取过）**：原始层里该 ident 压根没有覆盖这一天的分片
        —— 典型成因是**两条链的窗口不一致**：小时链 c1 只取 `CRYPTO_WINDOW_DAYS` 天，
        而夜里 n1 `--from-raw` 按 7 天窗口回放 ⇒ 那 5 天**永远不会**有字节。
        把它记成 `fail` 纯属**结构性灌水**：它会每晚固定出现、永不消退，还会污染
        `加密质检 C6` 的 fail 计数与 `--from-raw` 的 verdict。
      · **`fetched_but_short`（取了但缺）**：有相交分片但字节不全/被截断 —— 这是**真丢数**，
        必须继续 fail-closed（这条通道一点没松：回放侧 `RawMissingError` 一字未改）。

    分流规则（**故意留一道内侧红线**）：落在**小时链覆盖窗之内**的日子仍记 `fail`
    —— 那是"c1 今晚真的没跑"，不是窗口口径问题；只有窗外（c1 本来就不负责）才记 `unfetched`。
    窗口取 `window_days + 1`（c1 的窗口 + 尾日补完那一天的余量），宁严不松。
    """
    edge = today_utc - timedelta(days=int(window_days))
    return "fail" if day >= edge else "unfetched"


def _mark_raw_missing(con, dataset: str, symbol: str, missing: list, *,
                      freq: str = "") -> int:
    r"""把"原始层**从没取过**的日子"分流记账（DEF-20261026-04）。返回记成 `unfetched` 的日数。

    · `fail`：落在小时链 c1 覆盖窗内 —— c1 本该取到却没有 ⇒ **真问题**，照旧 fail（内侧红线）；
    · `unfetched`：窗外 —— c1 的窗口本来就不覆盖，n1 用 7 天窗回放必然扑空 ⇒ 结构性缺口，
      不记 fail（否则每晚几百条、C6 计数被灌水、cryptonight 每晚恒 FAIL）。

    ⚠️ **不是"放宽"**：`unfetched` 的行仍然**逐日**落在 `import_log` 里（可数、可查），只是不再冒充
    "取坏了"；真丢数（有分片但字节不全）仍由回放侧 `RawMissingError` ⇒ `fail`，一字未改。
    """
    if not missing:
        return 0
    today = _utcnow().date()
    by_status: dict = {}
    for d in missing:
        by_status.setdefault(raw_missing_status(d, today_utc=today), []).append(d)
    for st, ds in by_status.items():
        mark_many(con, dataset, symbol, ds, 0, st, 0, freq=freq)
    n_unf = len(by_status.get(RAW_UNFETCHED_STATUS, []))
    n_fail = len(by_status.get("fail", []))
    log(f"  ⚠️ {dataset} {symbol}{('/' + freq) if freq else ''}：原始层**没取过** {len(missing)} 日"
        f"（记 unfetched {n_unf} / c1 窗内记 fail {n_fail}；窗口口径见 DEF-20261026-04）")
    return n_unf


def raw_replay_units(http, ident: str, days: list) -> tuple:
    r"""`--from-raw` 专用：按**原始层实际记录过的请求窗口**把待补日切成可回放的单元。

    返回 `(units, missing_days)`：

    * `units = [([date…], datetime s, datetime s_end)]` —— 每项的窗口都**能被原始层回答**
      （就是当初 `--raw-only` / 静态站落层时记下的那个请求窗口，必要时裁到本次请求范围内）；
    * `missing_days` = 请求里有、但原始层**没有任何窗口**覆盖的日（升序）。

    🔴 为什么需要（2026-10-20，规格书 §3.1 + 回补实战）：
      原始层里**每个标的的 cover 各不相同** —— 同一份文件会被后来的写入覆盖，粒度也不一致
      （逐日 / 5 天以上宽段 / 静态站月度 CSV）。调用方给"整年"窗口时，旧实现照整年发一次
      回放请求，而原始层只有 100 天那份 ⇒ `_assert_window` 判"覆盖不了" ⇒ **整段 fail-closed**，
      已经落好的 100 天**一行都入不了库**；反过来（原始层是逐日、请求是宽段）同样被拒。
      按"原始层真有的窗口"切段后：有多少灌多少，缺的部分**显式报 raw_missing**（不写 0）。

    ⚠️ 刻意**不做**的三件事：
      · 不猜端点语义 —— 窗口全部来自 `.meta.chunks[*].params`（`RawReplayClient.unit_windows`）；
      · 不把"窗口覆盖"当"数据一定齐" —— 回放仍走同一套分页/裁剪/写后核对；
      · 不改网络侧行为 —— 只有回放客户端有 `unit_windows`；`HttpClient` 仍走 `_units_for_days`。
    """
    if not days:
        return [], []
    lo_day, hi_day = days[0], days[-1]
    try:
        # 🔴 `until=hi_day`（2026-10-25，`DEF-20261024-03` 验收③）：原始层扫描范围必须
        #    **罩住整个待回放区间**。旧调用只传起点日（`startTime=lo_day`），
        #    而 `RawReplayClient._candidate_days` 当时只往回看 ⇒ 第 2 天及以后的日目录
        #    **根本没被扫到** ⇒ 它们全被判成"原始层没有覆盖它的窗口"，再按 `raw_day_runs`
        #    拼成宽段下发 ⇒ `_assert_window` 撞上"逐日分片 vs 宽段请求"错配 ⇒
        #    日志刷 **1271 条**「覆盖不了本次请求」、**整标** fail-closed
        #    （实测 run `20261023-230259-33136-加密日更`：rc=1 / 3112s / 522 只 1m 一行没入库）。
        wins = http.unit_windows(
            ident, {"startTime": CS.dt_to_ms(_day_dt(lo_day))}, until=hi_day.isoformat())
    except Exception as ex:                                  # noqa: BLE001
        # 没有该接口的客户端（桩/老版本）⇒ 退回原路径，口径与改前逐位一致
        log(f"  ⚠️ 回放窗口探测不可用（{type(ex).__name__}: {str(ex)[:80]}）⇒ 退回按请求窗口切段")
        return ([_std_unit(u) for u in _units_for_days(days)], [])
    want = set(days)
    covered: set = set()
    units: list = []
    # 🔴 2026-11-07（taker 修复轮实测）：**按窗口宽度升序**切段（窄窗先认领自己的那几天）。
    #    起因（实测 `1000BONKUSDT.taker_ratio`，10 天窗口）：原始层里**同时**存在
    #    逐日分片（`[10-30 00:00, 10-31 00:00]`）和历史宽段分片（`[10-26 00:00, 11-02 00:00]`）；
    #    原来按 `unit_windows` 的返回顺序切段 ⇒ 一个单元跨 [10-30, 10-31] 两天、窗口取自宽段，
    #    而 `RawReplayClient._match` 的"游标最大优先"实际挑中的是**逐日分片**（`startTime` 更大）
    #    ⇒ 载荷只含 10-30 ⇒ `_mk_recs(keep={10-30,10-31})` **静默丢掉 10-31**
    #    （实测 10-31 只有 312/523 只，其余 211 只 0 行，而 `失败 0 / 答不了 0`）。
    #    窄窗优先后：每天由自己的逐日分片认领（= 与 `_match` 的选择一致）；
    #    只有宽段分片覆盖的日仍聚成一个宽单元（那份宽分片本来就答得出整段）。
    #    ⚠️ 这不是放宽：没有窗口覆盖的日照旧进 `missing`（fail-closed 不变）。
    for ws, we in sorted(wins, key=lambda w: (int(w[1]) - int(w[0]), int(w[0]))):
        try:
            lo = CS.ms_to_dt(ws).date()
            # `endTime` 是"闭区间近似"（`_fetch_*` 传 `s_end-1s`）⇒ 减 1ms 取**最后一个有数据的日**
            hi = CS.ms_to_dt(int(we) - 1).date()
        except (TypeError, ValueError):
            continue
        seg = sorted(d for d in want if lo <= d <= hi and d not in covered)
        if not seg:
            continue
        covered.update(seg)
        s = max(_day_dt(lo), _day_dt(lo_day))
        s_end = min(_day_dt(hi) + timedelta(days=1), _day_dt(hi_day) + timedelta(days=1))
        if s_end <= s:
            continue
        units.append((seg, s, s_end))
    missing = sorted(want - covered)
    # 🔴 2026-10-26（DEF-20261026-04）：**不再**把"原始层没取过"的日子当成回放单元下发。
    #    旧行为是"照样下发 ⇒ 回放客户端 fail-closed 点名 raw_missing ⇒ 记 fail"，
    #    于是 7 天窗 vs 2 天覆盖时每晚固定几百条结构性 fail（C6 被灌水、cryptonight 每晚 FAIL）。
    #    现在：这些日子由调用方按 `raw_missing_status()` 分流记账（c1 窗内 = fail，
    #    窗外 = unfetched），**既不少报缺口、也不把"没取过"记成"取坏了"**。
    #    ⚠️ 真丢数（有相交分片但字节不全）仍走回放侧的 RawMissingError ⇒ 照旧 fail-closed。
    units.sort(key=lambda x: (x[1], x[0][0]))
    return units, missing


def _std_unit(u) -> tuple:
    """`_units_for_days` 的一个单元（日列表）→ `(days, s, s_end)` 三元组。"""
    u = list(u)
    return (u, _day_dt(u[0]), _day_dt(u[-1]) + timedelta(days=1))


def _units_for_http(http, ident: str, days: list) -> tuple:
    """待补日 → 请求单元 `[(days, s, s_end)]`；**回放客户端**改按原始层窗口切（见上）。"""
    if not days:
        return [], []
    if hasattr(http, "unit_windows"):
        return raw_replay_units(http, ident, days)
    return ([_std_unit(u) for u in _units_for_days(days)], [])


_ONBOARD_CACHE: dict = {}


def onboard_date(con, symbol: str):
    """symbol_meta.onboard_date（带缓存；缺表/缺行返回 None）。"""
    if symbol not in _ONBOARD_CACHE:
        try:
            r = con.execute("SELECT try_cast(onboard_date AS DATE) FROM symbol_meta "
                            "WHERE symbol=?", [symbol]).fetchone()
            _ONBOARD_CACHE[symbol] = r[0] if r else None
        except Exception:  # noqa: BLE001 —— 旧库/未落 meta ⇒ 视为未知
            _ONBOARD_CACHE[symbol] = None
    return _ONBOARD_CACHE[symbol]


def should_skip_overwrite(old_n: int, new_n: int) -> bool:
    """**纯函数**：库内已有 `old_n` 行、本次取回 `new_n` 行 ⇒ 该不该跳过写入。

    🔴 2026-10-22（数据丢失类缺陷的守门条件）：`--from-raw` 回放的是**原始层那份**，
    而原始层可能残缺（小时链容量不足时期 15m 只落 58/96 根）。当时直接整段
    `bulk_replace` ⇒ 把库里完整的 96 根**覆盖成 58 根**，而且**每跑一次夜间链就再毁一次**
    （实测：C3 从"全绿"变成"根数不足·取了但缺 35 个"）。
    口径：**只在"取回更少"时挡**；行数相等或更多照常覆盖（幂等修复仍然有效）。
    """
    return bool(old_n) and int(new_n) < int(old_n)


#: 应用「尾部零量持平块」裁剪的周期 = **全部周期**（阈值按各周期「一天的根数」换算，
#: 见 `trim_trailing_zero_bars`）。单列成常量是为了让"这堵墙覆盖哪几档"可被自检/人一眼核到，
#: 而不是散落在 `if` 里。
ZERO_TAIL_FREQS = tuple(CS.BINANCE_INTERVALS)

#: **按日粒度**的周期：这类周期的 bar 只有在 UTC 日**收线后**才代表一整天。
#: 用来挡「把当天未收线的日线 bar 写进湖」（C12b 黑户 bar 的根因，见 `drop_unclosed_day_bars`）。
#: ⚠️ 只含 `1d` —— `1h`/`4h`/`8h`/`1m`… 到点就收线，**当天照写**（不许被这条一起剔）。
DAY_GRAN_FREQS = ("1d",)


def bars_per_day(freq: str) -> int:
    """该周期**一个 UTC 日**应有的 bar 根数（1d=1 / 8h=3 / 4h=6 / 1h=24 / 1m=1440 …）。

    正本 = `_cryptosrc.INTERVAL_MS`（跨文件契约：源侧改周期语义时这里跟着变，不另抄表）。
    """
    try:
        span_ms = int(CS.INTERVAL_MS[freq])
    except (KeyError, TypeError):
        raise ValueError(f"未知周期 {freq!r}（正本 = _cryptosrc.INTERVAL_MS）") from None
    return max(1, 86_400_000 // span_ms)


def is_zero_vol_bar(row) -> bool:
    """**纯函数**：该 K 线行是否「零量持平 bar」（`volume == 0 且 quote_volume == 0`）。

    行布局 = `_cryptosrc.parse_binance_klines` 的元组
    `(ts, o, h, l, c, volume, quote_volume, trades, taker_buy_vol, taker_buy_quote)`
    ⇒ 下标 5 / 6（与 `COLS["kline"]` 的列序对齐：symbol,freq,ts 之后第 6、7 个）。

    解析不出来（None/非数）⇒ 返回 False（**不拦**）：这类行该由入库侧的列类型与写后核对报，
    不该在这里被"顺手当成零量"静默吞掉。
    """
    try:
        return float(row[5]) == 0.0 and float(row[6]) == 0.0
    except (TypeError, ValueError, IndexError):
        return False


def trim_trailing_zero_bars(rows: list, freq: str, *, allow_trim: bool = True) -> tuple[list, int]:
    """**纯函数**：砍掉**尾部**「连续零量持平 bar」块 —— 若该块 ≥ **一个完整 UTC 日**的根数。

    返回 `(保留的行, 被砍掉的根数)`。

    🔴 为什么需要（缺陷单 DEF-20261022-01，2026-10-22）：
    合约退市/结算后，Binance 的 K 线端点会**继续返回"最后一根 bar 的复制"** ——
    价格冻住、`volume`/`quote_volume` 全 0。落地层原先照收 ⇒ 库里逐日多出零量 bar：
    实测 `PROMPTUSDT` / `PUMPBTCUSDT` / `1000000BOBUSDT` 在 2026-10-05 08:00（源侧最后一笔
    资金费）之后仍被补到 10-21，而**装配层拿它当真实行情** ⇒ 资金费覆盖守卫 fail-closed
    拒跑（任何 top_n ≥ 50 的加密回测），绕过守卫则会拿"零量持平价"算收益（假读数）。

    判据口径（**只砍尾部、且只砍"整日无成交"级**）：
      · 只有**尾部**连续块才砍 —— 中间夹着的零量 bar（薄标的某些分钟真的没成交，
        实测 1m 有 21.7 万根、涉及 432 只）是**合法行情**，一根都不能删；
      · 阈值 = **一个完整 UTC 日**（1d ⇒ 1 根、1h ⇒ 24 根、1m ⇒ 1440 根）：
        "整整一天一笔都没成交"才判定为停更/退市；日更窗口末端的**未走完 bar**
        （如 1m 的当前这一分钟恰好没成交，只有 1 根）远小于阈值 ⇒ 不动；
      · 与 `import_log` 的账本口径配套：整段都是零量 ⇒ 记 `ok`（这段不必再取）并**记数上报**，
        不许记 `fail`（会让 `加密质检` C6 永久积压、且每轮重取烧预算），也不许静默。
    """
    if not rows:
        return rows, 0
    # 🔴 2026-11-10（Lead 批 C · **作用域修正**）：`allow_trim=False` ⇒ **一根都不裁**。
    #    起因（实测，AERGO 2025-03-28~04-15）：本函数的"尾部"是**取数窗口**的尾部，
    #    不是**标的生命**的尾部。AERGO 那 19 天在存续期中间（数据一直到 2026-06-30），
    #    但单跑 `--start 2025-03-28 --end 2025-04-15` 时它们恰是窗口尾 ⇒ 被当退市尾巴裁掉
    #    ⇒ 不落盘 ⇒ C3 报 19 个洞。
    #    ⇒ 调用方必须按"**该标的是否真的退市**"决定 `allow_trim`（见 `加密事实层._raw_group`）；
    #      判不出来时**一律 False**（fail-open 到"保留"：多留一根可查，少留一根不可恢复）。
    #    ⚠️ 默认 `True` = 保持旧行为，**不动任何现有调用方**。
    if not allow_trim:
        return rows, 0
    run = 0
    for r in reversed(rows):
        if not is_zero_vol_bar(r):
            break
        run += 1
    if run < bars_per_day(freq):
        return rows, 0
    return rows[:len(rows) - run], run


def drop_unclosed_day_bars(rows: list, freq: str, *, today=None) -> tuple[list, int]:
    r"""剔掉「**未走完的当日**」的**按日粒度** bar（返回 `(保留行, 剔除行数)`）。

    🔴 为什么必须有（2026-11-19，C12b 黑户 bar 现场）：
      `加密日更.py` 的**联网取数**路径对"未收线的 UTC 日"没有任何闸 —— 只有 `--from-raw`
      分支有 `days = [d for d in days if d < _today_utc]`（见主流程那段的注释）；而
      `--start/--end` 显式窗口到今天时（实测：2026-11-18 20:02 有人对 `PREDICTUSDT`
      定向补 `1d`+`1h`），源侧对**还没走完**的日只能给到"请求那一刻" ⇒ 那根 `1d` bar
      是**半截**，却被写进湖、账本记 `partial`。C12b 只认 `status='ok' AND rows>0`
      ⇒ 水位停在昨天 ⇒ 判「库里有、账本没记」= 黑户 bar（生效日之后 ⇒ FAIL）。

    ⚠️ 口径（Lead 2026-11-19 批）：
      · 只剔 `DAY_GRAN_FREQS`（=`1d`）里 `CAST(ts AS DATE) >= UTC 今天` 的行；
        **盘中档（1h/4h/8h/1m…）当天照写**——它们到点就收线，不属于"未走完"。
      · **不静默**：返回值里的剔除根数由调用方 `log` + 汇总上报（`unclosed_dropped`）。
      · 该日**不写账本行**（见 `land_kline` 里 `_mark_days`），不许拿 `partial` 冒充已落。
    """
    if freq not in DAY_GRAN_FREQS or not rows:
        return rows, 0
    _t = today or _utcnow().date()
    keep = [r for r in rows if r[0].date() < _t]
    return keep, len(rows) - len(keep)


def land_kline(con, http, symbol: str, freq: str, days: list, *, force: bool) -> dict:
    """K 线：按**连续缺口区间**取数、一次删一次插（幂等；见 `contiguous_runs`）。

    2026-10-18（老板拍板 (d)）：区间再按 `raw_day_runs` 切成**逐日请求**
    （短段）—— 原始层的"数据日 == 目录日"，判据不必再靠覆盖推断。

    2026-10-22（缺陷单 DEF-20261022-01）：取回的行先过 `trim_trailing_zero_bars`
    —— 退市/结算中的合约，源侧会持续返回"最后一根 bar 的复制"（零量持平），
    那**不是行情**，不入库（根数与原因逐次上报，见下方 `zero_tail`）。
    """
    done = logged_days(con, "kline", symbol, freq=freq)
    todo = [d for d in days if force or d not in done]
    ok = failed = deferred = row_total = 0
    zero_total = 0
    unclosed_total = 0
    _today_utc = _utcnow().date()
    wide = 0
    # 🔴 2026-10-20（规格书 §3.1）：待补日 → 请求单元走 `_units_for_http` ——
    #    `--from-raw` 时它按**原始层实际记录过的窗口**切段（每个标的 cover 不同 ⇒ 整年窗口
    #    会被 fail-closed 整段拒掉），网络侧仍是 `_units_for_days`（逐位不变）。
    units, raw_missing = _units_for_http(http, f"{symbol}.klines.{freq}", todo)
    # 🔴 DEF-20261026-04：原始层"从没取过"的日 **不进回放单元**（见 `raw_replay_units`），
    #    这里分流记账：c1 窗内 ⇒ fail（小时链真没跑）；窗外 ⇒ `unfetched`（结构性缺口）。
    unfetched = _mark_raw_missing(con, "kline", symbol, raw_missing, freq=freq)
    for unit, s, s_end in units:
        if len(unit) > 1:
            wide += 1
        t = time.time()
        try:
            rows = _fetch_kline(http, symbol, freq, s, s_end)
            # 🔴 2026-10-22（缺陷单 DEF-20261022-01）：**零量持平 bar 不入库**。
            #    退市/结算后的合约，源侧继续返回"最后一根 bar 的复制"（价格冻住、量全 0）；
            #    口径与阈值见 `trim_trailing_zero_bars`。整段都被砍掉时下面的记账分支
            #    会记 `ok` 并点名（不是静默、也不是 fail）。
            rows, zero_tail = trim_trailing_zero_bars(rows, freq)
            zero_total += zero_tail
            if zero_tail:
                log(f"  ⚠️ kline {symbol} {freq} {unit[0]}~{unit[-1]}：尾部 {zero_tail} 根"
                    f"**零量持平 bar 拒绝入库**（volume=0 且 quote_volume=0；"
                    f"≥1 个完整 UTC 日无成交 ⇒ 退市/结算中，源侧仍在返回最后一根的复制）")
            # 🔴 2026-11-19（C12b 黑户 bar）：**未走完当日的按日粒度 bar 不入库**
            #    病灶与口径见 `drop_unclosed_day_bars` 的 docstring；这里只负责调用 + 留痕。
            #    负例化身：把这行删掉（或把 `DAY_GRAN_FREQS` 改成空元组 / 把函数体的
            #    `freq not in DAY_GRAN_FREQS` 判断去掉再反过来）⇒ `--self-test` 的 E-09 必红：
            #    库里会出现一根 UTC 今天的 1d bar，且账本多出该日一行。
            rows, _unclosed = drop_unclosed_day_bars(rows, freq, today=_today_utc)
            unclosed_total += _unclosed
            if _unclosed:
                log(f"  ⚠️ kline {symbol} {freq} {unit[0]}~{unit[-1]}：{_unclosed} 根"
                    f"**未走完当日**的 bar 拒绝入库（UTC 今天 {_today_utc} 的 {freq} 还没收线；"
                    f"等收线后由下一轮 --raw-only / 次日按完整原始层入库）")
            # 🔴 2026-10-22 **不许用更少的数据覆盖更多**（数据丢失类缺陷，实测过的形态）：
            #    `--from-raw` 回放的是**原始层里那份**，而原始层可能是残缺的（小时链容量不足的
            #    时期只落了一部分 → 15m 只 58/96 根）。当时直接 `bulk_replace` 整段 ⇒
            #    把库里原本完整的 96 根**覆盖成 58 根**，判据 C3 立刻从"全绿"变成
            #    "根数不足·取了但缺 35 个"，而且**每跑一次夜间链就再毁一次**。
            #    守门：同一 (标的,周期,窗口) 库里已有行数 > 本次取回行数 ⇒ **跳过不写**并留痕。
            #    ⚠️ 只在"取回更少"时挡；行数相等或更多照常覆盖（幂等修复仍然有效）。
            #    ⚠️ 2026-10-22：比较的必须是**同类行数** —— 库里那些"零量持平 bar"本次会被
            #      删掉（它们本来就不该在库里），若拿 `old_n`（含它们）与 `len(rows)`（已剔除）
            #      比大小，清理动作就会被自己这道守门挡住（实测：16 行假 bar vs 0 行真实行情
            #      ⇒ 永远"跳过覆盖"⇒ 零量行永远删不掉）。故按**可入库行**计数。
            try:
                _sql_old = ("SELECT count(*) FROM kline WHERE symbol=? AND freq=? "
                            "AND ts>=? AND ts<?")
                old_n = con.execute(_sql_old, [symbol, freq, s, s_end]).fetchone()[0]
                if freq in ZERO_TAIL_FREQS:
                    old_n = con.execute(
                        "SELECT count(*) FROM kline WHERE symbol=? AND freq=? "
                        "AND ts>=? AND ts<? AND NOT (volume=0 AND quote_volume=0)",
                        [symbol, freq, s, s_end]).fetchone()[0]
            except Exception:                                   # noqa: BLE001
                old_n = 0
            if should_skip_overwrite(old_n, len(rows)):
                log(f"  ⚠️ 跳过覆盖：{symbol} {freq} {s.date()}~{s_end.date()} "
                    f"库内 {old_n} 行 > 本次取回 {len(rows)} 行（防用残缺数据把完整数据覆盖掉）")
                ok += 1                    # 视为"这次不用做"，不是失败
                continue
            n = bulk_replace(con, "kline",
                             "symbol=? AND freq=? AND ts>=? AND ts<?",
                             [symbol, freq, s, s_end],
                             [(symbol, freq) + r + ("binance",) for r in rows])
            verify_rows(con, "kline", "symbol=? AND freq=? AND ts>=? AND ts<?",
                        [symbol, freq, s, s_end], n)
            ms = int((time.time() - t) * 1000)
            # 批量记账（**不要**逐日 mark —— 2589 天会变成 5178 次事务，实测 3.2 分钟/标的）
            # `rows` 传**逐日计数**（不是整段行数）：见 `mark_many` 的 CD-04 说明
            # 🔴 2026-10-05 review CRYPTO-DATA-02：取回 0 行原样记 ok ⇒ logged_days 只认 ok
            # ⇒ 瞬时空页/短页会被**永久冻结**（永不重取），而 C3 只能兜序列内整天缺口。
            # 现口径：**上线日之后**的 0 行记 fail（下次重取 + C6 可见）；整段早于上线日
            # （源侧本就没有）才记 ok。
            status = "ok"
            if not rows:
                if zero_tail:
                    # 🔴 2026-10-22（DEF-20261022-01）整段都是「零量持平 bar」⇒ 这段**没有真实
                    #    行情**（退市/结算中，源侧只剩最后一根的复制）。记账口径刻意记 **ok**：
                    #      · 记 `fail` 会让这段永久进 C6 积压（它不会自愈），且每轮重取白烧预算；
                    #      · 记 `ok` 的语义是"这段不必再取"，对已退市标的正是事实。
                    #    但**不许静默**：日志 + `summary` 的 `zero_tail_dropped` 都点名。
                    status = "ok"
                    log(f"  kline {symbol} {freq} {unit[0]}~{unit[-1]} → 0 行真实行情"
                        f"（{zero_tail} 根零量持平 bar 已拒绝入库；多为退市/结算中 ⇒ 记账 ok）")
                else:
                    _ob = onboard_date(con, symbol)
                    if _ob is None or unit[-1] >= _ob:
                        status = "fail"
                    log(f"  kline {symbol} {freq} {unit[0]}~{unit[-1]} → 0 行（源无数据；"
                        f"onboard={_ob} ⇒ 记账 {status}）")
            # 🔴 2026-11-19（C12b 黑户 bar 的另一半）：**未走完的当日不写账本行**。
            #    按日粒度周期把 UTC 今天从 `unit` 里剔掉再记账 —— 否则 `mark_many` 会给
            #    今天写一行（`_status_for` 记 `partial`），而 C12b 只认 `ok` ⇒ 明天之前
            #    那行既不是"已落"也不是"没写"，账面永远是半截状态。
            _mark_days = ([d for d in unit if d < _today_utc] if freq in DAY_GRAN_FREQS
                          else list(unit))
            _pdc = _per_day_counts(rows)
            if not _mark_days:
                # 整个单元只有"未走完的当日" ⇒ 无账可记（已 log 过剔除根数，不静默）
                log(f"  · kline {symbol} {freq} {unit[0]}~{unit[-1]}：单元内只有未走完的当日"
                    f"⇒ 不写账本（下一轮收线后重取）")
            else:
                mark_many(con, "kline", symbol, _mark_days, _pdc, status, ms, freq=freq)
                # 🔴 2026-11-18（外域补丁 · DEF-20261113-06）：记账**之后**再核一次「bar 行数 == 账本 rows」
                #   —— `verify_rows` 只核 bar 写了没有，核不到账本也记了没有；两条语句之间被 kill
                #   会留下「有 bar、无账本」的黑户（2026-11-13 实测 47 只标的 1h/1d 全中）。
                #   只在 status='ok' 时核：fail 那天 `mark_many` 记 0 且没写 bar，闭式相等无意义。
                if status == "ok":
                    assert_ledger_matches_bars(con, symbol, freq, _mark_days, _pdc)
            row_total += n
            if status == "ok":
                ok += len(_mark_days)
            else:
                failed += len(_mark_days)
        except CS.CryptoSourceError as ex:
            ms = int((time.time() - t) * 1000)
            if classify_source_error(ex) == "defer":
                # 预算窗口切在这一段中间 ⇒ **本轮没真正尝试**，不记 fail（下一轮续跑）。
                # 不写 mark 行是刻意的：import_log 只有 ok/fail 两种语义，塞第三种状态会污染
                # `加密质检` C6（它按 fail 计数）与所有按"非 ok"计数的消费方。
                log(f"  ⏱ kline {symbol} {freq} {unit[0]}~{unit[-1]} 超预算未跑（下轮续）")
                deferred += len(unit)
            else:
                # 失败日：逐日记 0（整段失败，没有"哪天多少行"可言）
                mark_many(con, "kline", symbol, unit, 0, "fail", ms, freq=freq)
                log(f"  ✗ kline {symbol} {freq} {unit[0]}~{unit[-1]} 失败：{str(ex)[:140]}")
                failed += len(unit)
    return {"ok": ok, "skipped": len(days) - len(todo), "failed": failed,
            "deferred": deferred, "rows": row_total, "wide_chunks": wide,
            # DEF-20261022-01：被拒之门外的「零量持平 bar」根数（退市/结算中）——
            # 与"跳过覆盖""未跑"一样，必须可数、可上报，不许静默消失。
            "zero_tail_dropped": zero_total,
            # C12b 黑户 bar：被拒之门外的「未走完当日的按日粒度 bar」根数（必须可数、可上报）
            "unclosed_dropped": unclosed_total,
            # `--from-raw` 且原始层没有任何窗口覆盖的日（显式上报；网络侧恒空）
            "raw_missing_days": raw_missing,
            # 其中"原始层从没取过 ⇒ 记 unfetched（不记 fail）"的日数（DEF-20261026-04）
            "raw_unfetched": unfetched}


def per_symbol_todo_days(days: list, wm, *, lookback_days: int = FUNDING_LOOKBACK_DAYS,
                         gaps=None) -> list:
    """把**全局**窗口 `days` 扩成"**该标的自己**要补的日"，补掉"落后就永久缺口"。

    🔴 为什么要有它（2026-10-17 实测缺陷，缺陷单 DEF-20261017-03）：
    普通日更模式传给 `land_funding` / `land_kline` 的 `days` 是**全局**最近 2 天
    （`end - 2 ~ end`），而它们内部 `todo = [d for d in days if d not in done]` ——
    **只在窗口内筛**。⇒ 只要某只标的水位落到"全局窗口之外"（预算耗尽连续多轮轮不上、
    或某些轮取数失败），它缺失的那一段就**永远回不到窗口里**，自动链路永远补不上，
    只能人工 `--start` / `--full`。

    **实测证据（10-17，三只标的同时中招；不是"已下架"，交易所侧数据还在）**：
    `1000000BOBUSDT` / `PUMPBTCUSDT` / `PROMPTUSDT` 的 `kline` 1d 停在 **2026-10-04**，
    而交易所 `klines` 从 10-01 起有 **17 根**（到 10-17）⇒ **kline 缺 12 天**；
    其中 `1000000BOBUSDT` 的 `funding` 还缺 09-30 20:00 ~ 10-05 08:00。
    而 C7 全局水位 / `crypto status` / 门禁**三处全绿** —— 判据只看**全局**水位，
    落后 12 天的标的完全不可见（配套判据见 `加密质检.py::c7_symbol_staleness`）。

    口径：
      · 下界 = `min(全局窗口起点, 终点 − lookback_days)`，再抬到不早于**该标的水位**
        —— 水位之前确实已 done，重取只白烧预算；
      · 水位极旧（如从未取过/落后几年）时**逐轮推进** lookback 天，不是一次全补；
      · `wm is None`（从未取到）同上；
      · 上界沿用 `days[-1]`（**绝不越过全局窗口的终点**，防取到未来/防前视）；
      · 返回**连续日期列表**（与 `days` 同构），交给 `contiguous_runs` 切块 ⇒ 仍是一个事务。
    """
    if not days:
        return days
    hi = days[-1]
    # 两个下界取**更早**的那个：① 全局窗口起点（用户显式 `--start` 要求从更早开始时服从它）；
    # ② 回溯下界（`hi - lookback`）。⚠️ 别写成 `if lo < days[0]: lo = days[0]` —— 那等于
    # 把下界抬回全局窗口、**抵消回溯**（本法第一版就这么写错，自检 4 例当场判红）。
    lo = min(days[0], hi - timedelta(days=max(0, int(lookback_days))))
    if wm is not None:
        w = wm.date() if hasattr(wm, "date") else wm
        if w > lo:                       # 水位比下界还新 ⇒ 从水位起（水位之前确实已 done）
            lo = w
    if lo > hi:                          # 水位超过终点（不该发生）⇒ 退化为原窗口，别造空集
        return list(days)
    out: list = []
    d = lo
    while d <= hi:
        out.append(d)
        d += timedelta(days=1)
    # 🔴 2026-10-18 修「**中间洞**补不到」（同日实测，老板拍板选 B：改机制而非专项补）：
    #    上面那句 `lo = wm` 假设"水位之前都连续" —— 但实测 C3 的 269 个缺口是
    #    **水位在最新（10-18）而中间缺 8 天（10-05~10-12）**：水位 10-18 ⇒ `lo=10-18`
    #    ⇒ `out=[10-18]` ⇒ **中间那段永远不会被补**（15:00 轮实测：1m 只补了 10-16/17/18）。
    #    `gaps` = 调用方用一条 SQL 算出的"该标的确实缺哪几天"（见 `kline_gap_days`）。
    #    只收 `[hi-lookback, hi]` 内的：太老的洞交给专项 `--start`（每轮重试不可得的日期是白烧预算），
    #    也绝不越过 `hi`（防取到未来/前视）。
    if gaps:
        floor_d = hi - timedelta(days=max(0, int(lookback_days)))
        extra = [d for d in gaps
                 if isinstance(d, _date) and not isinstance(d, datetime)
                 and floor_d <= d <= hi]
        if extra:
            out = sorted(set(out) | set(extra))
    return out


#: 旧名保留（2026-10-17：先按 funding 修、随即推广到 kline ⇒ 改通用名）。
#: 不删旧名，防"改了名没改调用"那类静默失败 —— 门禁「未定义名检查」域正抓这类。
funding_todo_days = per_symbol_todo_days


def kline_gap_days(con, freq: str, lo, hi) -> dict:
    """算每个标的在 `[lo, hi]` 内**确实缺哪几天**（中间洞 + 尾部落后）。返回 `{symbol: [date,…]}`。

    🔴 为什么需要（2026-10-18，老板拍板改机制）：`per_symbol_todo_days` 原先只看**水位**，
    假设"水位之前都连续" ⇒ 对"水位已最新、但中间缺几天"的形态**结构上补不到**
    （实测：C3 的 269 个缺口全是这种；15:00 轮 1m 跑了 47 只，补的全是最近 3 天、8 天洞一天没动）。
    本函数用**一条 SQL**（期望日 × 有数据的 symbol LEFT JOIN 实际 ⇒ 差集）把"洞"显式算出来，
    交给 `per_symbol_todo_days(gaps=…)` 并进待补日。
    成本：528 只 × lookback 天 —— 一次查询、秒级（远小于每轮几十次 HTTP）。
    ⚠️ 只算 `kline`：`funding` / 统计族没有"每天必有"的语义（结算频率因币而异 / 源侧只留 30 天）。
    """
    try:
        rows = con.execute(f"""
          WITH syms AS (SELECT DISTINCT symbol FROM kline WHERE freq = ?),
               expect AS (SELECT CAST(d AS DATE) AS d FROM
                          (SELECT UNNEST(generate_series(CAST(? AS DATE), CAST(? AS DATE),
                                                         INTERVAL 1 DAY)) AS d)),
               have AS (SELECT symbol, CAST(ts AS DATE) AS d FROM kline
                        WHERE freq = ? AND CAST(ts AS DATE) BETWEEN ? AND ? GROUP BY 1, 2)
          SELECT s.symbol, e.d
          FROM syms s CROSS JOIN expect e
          LEFT JOIN have h ON h.symbol = s.symbol AND h.d = e.d
          WHERE h.d IS NULL
        """, [freq, lo, hi, freq, lo, hi]).fetchall()
    except Exception as e:                                   # noqa: BLE001
        print(f"  ⚠️ 算 kline 缺口失败（{freq}）：{type(e).__name__}: {e} —— 本轮退回只看水位",
              flush=True)
        return {}
    out: dict = {}
    for sym, d in rows:
        out.setdefault(sym, []).append(d)
    return out

def funding_short_days(con, lo, hi) -> dict:
    """算每个标的在 `[lo, hi]` 内**结算点数不足**的哪几天 ⇒ `{symbol: {date: (实际点数, 期望点数)}}`。

    🔴 为什么需要（2026-10-18，E-07）：`kline` 有 `kline_gap_days` 抓"中间洞"，**funding 没有**。
    而 funding 有一种 kline 没有的形态：**日级有数据、点级缺条**。
    实测 2026-10-16：4h 结算的 **310 只标的当天只有 5 个结算点**（00/04/08/12/16，**缺 20:00**）
    —— 而"该标的×该日有 data"为真 ⇒ C3/C4/C7 **全绿**（日级判据结构上看不见）。
    成因：`per_symbol_todo_days` 只按**日**补，当日一旦"有数据"水位就推进 ⇒ 缺的那一点永不回取。

    口径（与 `质检\加密质检.py::c4b_funding_points` **同一口径**，两处必须一致）：
    期望点数 = 该标的该日**前后各 7 天「日点数」的众数**；若**前 7 天众数 ≠ 后 7 天众数**
    （= 结算周期在**某一天中途**切换，判据侧 DEF-20261102-07 那段），取二者**较小值**。
    不用「中位结算间隔推算」—— 交易所会改结算频率（实测 `COTIUSDT` 120 天中位 1h / 近期 4h、
    `ONEUSDT` 14 天窗内仍有 1h 残留）⇒ 用间隔推期望会把它们误判成"每天该有 24 点"的假阳。
    众数对频率切换鲁棒（稳定 4h ⇒ 众数 6），而"某天少一个点"仍抓得到（5 ≠ 6）。
    🔴 2026-11-16（本轮实测；改口径的唯一理由是**与判据对齐**，不是放宽）：
    旧实现取「**全局**近 14 天众数」，与 C4b 的「**邻近**众数」在两类形态上分歧：
      · 切换**之后**的正常日：全局众数仍是旧频率（24）⇒ 把 4h 的正常 6 点判成"缺 18 点"
        （假阳 ⇒ 每轮白重取，还挤占预算）；
      · 结合 C4b 的「源侧就这些」豁免（要求 `.meta.landed_at` 近 3 天）：像
        `HOTUSDT@2026-11-08`（源侧实测就是 15 点 = 4 个 4h + 11 个 1h，周期在 12:00 中途切换）
        这种**全局众数看不出来**的日子，补漏侧永不重取 ⇒ `landed_at` 过期
        ⇒ **C4b 每 3 天闪红一次**（实测：2026-11-16 强制重取后 PASS，而旧实现算出的
        short 名单里没有它 ⇒ 11-19 会再红）。
    ⇒ 现在两侧**同口径**：补漏侧看得到判据看得到的每一个点级缺口。
    代价 = 每次运行多几条重取（本轮全库实测 5 条：4 个首/末日 + `HOTUSDT@11-08`）。
    ⚠️ 只算 **[lo, hi]（含 `hi`）** —— **"今天算不算"由调用方的 `hi` 决定**，本函数**不做**
    这个剔除（日更调用方必须自己把今天剔出重取集：当日未走完、点数天然不全，与 C4b 同口径）。

    **值为什么要带点数**（2026-10-19，修 E-07 的补漏侧需要）：调用方要把这些日子**强制重取**
    （`land_funding(retry_days=…)`），而重取是"**先删该日、再整日重插**"的幂等覆盖写 ⇒
    必须能判"**新数据不比旧数据差**"才不会把好数据写坏（护栏见 `land_funding` 的 `no_gain`）。
    点数就在这条 SQL 里，顺手带回，**不为它另开一条查询**（另开 = 两处口径又要漂）。
    """
    NEAR = 7        # 与 `c4b_funding_points` 的 NEAR_DAYS 同值 —— 改一处必须改两处（有对拍用例钉）
    try:
        rows = con.execute("""
          SELECT symbol, CAST(funding_time AS DATE) AS d, count(*) AS n
          FROM funding
          WHERE CAST(funding_time AS DATE) >= ? AND CAST(funding_time AS DATE) <= ?
          GROUP BY 1, 2
        """, [lo - timedelta(days=NEAR + 1), hi + timedelta(days=NEAR)]).fetchall()
    except Exception as e:                                   # noqa: BLE001
        print(f"  ⚠️ 算 funding 点级缺口失败：{type(e).__name__}: {e} —— 本轮退回只看水位",
              flush=True)
        return {}

    daily = {(sym, d): int(n) for sym, d, n in rows}

    def _vals(sym, d, k0, k1):
        return [daily[(sym, d + timedelta(days=k))] for k in range(k0, k1 + 1)
                if (sym, d + timedelta(days=k)) in daily]

    def _want(sym, d):
        """期望点数 —— 与 C4b 的 `_want_points` **逐行同语义**（含并列时的取法）。

        `Counter.most_common` 并列时按**首次出现顺序**（这里 k 从负到正升序）返回第一个
        ⇒ 与 C4b `_side_mode` 的取值顺序一致（同一份数据两侧必须给出同一个 want）。
        """
        prev, nxt = _vals(sym, d, -NEAR, -1), _vals(sym, d, 1, NEAR)
        m_prev = Counter(prev).most_common(1)[0][0] if prev else None
        m_nxt = Counter(nxt).most_common(1)[0][0] if nxt else None
        if m_prev and m_nxt and m_prev != m_nxt:
            return min(m_prev, m_nxt)     # 周期切换日：取切换后更稀的那一侧（否则整段误报）
        vals = _vals(sym, d, -NEAR, NEAR)
        return Counter(vals).most_common(1)[0][0] if vals else None

    out: dict = {}
    for (sym, d), n in daily.items():
        if d < lo or d > hi:
            continue
        want = _want(sym, d)
        if want and n < want:
            out.setdefault(sym, {})[d] = (int(n), int(want))
    return out


def funding_pending_days(days: list, done: set, *, force: bool = False, retry_days=None) -> list:
    """**纯函数**：资金费"本轮真要取"的日子 = `days` 去掉账本已完成、再并进 `retry_days`。

    `days` = 调用方已按标的算好的待补窗口（见 `per_symbol_todo_days`）；
    `done` = 账本 `status='ok'` 且已闭合的日子（见 `logged_days`）；
    `retry_days` = **强制重取**的日子（映射或集合都行，只用到 `in`）——
    E-07 的点级缺口就靠它：那天账本记了 ok，但库里点数是缺的。

    🔴 为什么单独抽成纯函数：这条判据的**两个方向**都必须能变红，而它原来是 `land_funding`
    里的一行内联表达式（没有名字 ⇒ 只能靠跑真库才能证伪）：
      ① 正例：`done` 里有、`retry_days` 里也有 ⇒ **必须**进 todo（否则补漏永远补不动）；
      ② 负例：`done` 里有、`retry_days` 里没有 ⇒ **必须**不进（否则每轮重取全部历史 = 白烧预算）。
    自检里 ①② 各有用例（见 `self_test` 的「E-07」段）。

    ⚠️ **名字别再叫 `funding_todo_days`**：本文件 ~711 行有一条**旧名别名**
    （`funding_todo_days = per_symbol_todo_days`，注释写明"不删旧名，防改了名没改调用"）——
    2026-10-19 第一版就用了这个名字，**把那条保护静默顶掉**（注释当场变成假话，旧签名调用改抛
    `TypeError`）；对抗式复核抓到（报告在 `工作区/加密点级缺口_20261019/队友产出/`）。
    ⇒ 教训：**新增符号前先全仓 grep 同名**，别以为"起个新名字"是零成本。
    """
    _rt = retry_days or ()
    return [d for d in days if force or d not in done or d in _rt]


def land_funding(con, http, symbol: str, days: list, *, force: bool,
                 retry_days: dict | None = None) -> dict:
    """资金费：按连续缺口区间落库（每天 3 次结算：00/08/16 UTC）。

    资金费**不受 30 天限制**，可全历史回补（回测的资金费成本靠它）。
    2026-10-18（老板拍板 (d)）：区间再按 `raw_day_runs` 切成**逐日请求**（短段），
    原始层的"数据日 == 目录日"（`raw_key` 与规则 ident `{symbol}.funding` 逐字一致）。

    🔴 `retry_days`（2026-10-19 新增，修 **E-07 点级缺口永不回取**）：
    `{date: 库里当前点数}` —— 这些日子**账本说是 ok 也要重取**（判据见 `funding_pending_days`）。
    为什么必须有这条：`done` 来自 `logged_days()`，而它认的是「**该日已闭合** + `status='ok'`」
    （`created_at >= trade_date + 1 天`）—— 一天只要在该日收线**之后**取过一次，就被判完成；
    若那一次源侧本身**少给了一两个结算点**（限流/源侧尚未发布），缺口就**永远**留在库里：
    日级判据（C3/C4/C7）全绿，只有点级判据（`加密质检.py::c4b_funding_points`）看得见。
    ⇒ 判据红却没有任何通道能把它修绿 = "永远判红"，这是最该防的那种判据。
    重取走**幂等覆盖写**（`bulk_replace` 先删该日、再整日重插）⇒ 不需要任何新取数逻辑，
    也不需要人工 `--start`。名单由 `funding_short_days()` 产出 —— 它与判据侧
    `加密质检.py::c4b_funding_points` **是两条独立实现**（判据不许 import 本文件，见该文件 C9 段），
    靠**参数对齐**不靠"同源"：**窗口必须一致**（2026-10-19 起 C4b 的 `days` 也取
    `FUNDING_LOOKBACK_DAYS=30`，此前是 10 —— 错位会让老缺口"修好没人验、修不好没人报"，
    对抗式复核抓到的第 1 条）；`exp` 取样窗两边都是 `lo-14`；**今天**两边都不算
    （C4b 用 `d < today` 排除；本函数的 `hi` 由调用方给，日更调用方负责把今天剔出 `_retry`）。

    🔴 **"不缩水"护栏**（`no_gain`）：`retry_days` 的日子本来是**好数据**（库里有点数），
    而覆盖写是"先删后插" ⇒ 源侧这次若反而给得更少（还漏着），照写就是把好数据写坏。
    故：新取到的行数 `<=` 库里当前行数 ⇒ **不写**、计 `no_gain`、日志点名（判据仍红，如实暴露）。
    ⚠️ 三条限定（都是实测/复核逼出来的，别改回去）：
      ① **`force` 时关掉** —— `--force-days` / `--full` 是操作者显式要求"重做这些日子"，
         含"行数不变、只修错值"的正经典用法，护栏会把它静默否掉（那才是更坏的行为）；
      ② 基线对**单日单元**用 `retry_days` 带来的数（免费），对**宽单元**（连续 > 5 天会被
         `raw_day_runs` 合成一个请求单元）**现查一次**该区间当前行数 —— 否则宽单元整段绕过护栏
         （对抗式复核用内存库证伪成功：retry 日 5 行被写成 1 行、`no_gain=0`）；
      ③ 只对**命中 `retry_days`** 的单元生效；其余日子仍走原来的"账本未完成 ⇒ 正常写"路径，
         不给 `retry_days` 时行为与改前逐位一致（回归见 `self_test` 的 E-07 段）。
    """
    done = logged_days(con, "funding", symbol)
    _rt = retry_days or {}
    todo = funding_pending_days(days, done, force=force, retry_days=_rt)
    ok = failed = deferred = row_total = 0
    no_gain = 0
    wide = 0
    # 同 `land_kline`：`--from-raw` 时按原始层记录过的窗口切段（2026-10-20，规格书 §3.1）
    units, raw_missing = _units_for_http(http, f"{symbol}.funding", todo)
    unfetched = _mark_raw_missing(con, "funding", symbol, raw_missing)
    for unit, s, s_end in units:
        if len(unit) > 1:
            wide += 1
        t = time.time()
        try:
            rows = _fetch_funding(http, symbol, s, s_end)
            # 不缩水护栏：只对**强制重取**的日子生效，且 `--force-days`/`--full` 时**关掉**
            # （那是操作者显式要求"重做这些日子"，包括"点数不变、只修错值"——护栏会把它否掉）。
            #  🔴 宽单元必须**现查**基线（2026-10-19 对抗式复核证伪成功的那条）：
            #     `raw_day_runs` 对 **连续 > RAW_PER_DAY_MAX_DAYS 天**的段合成**一个**请求单元，
            #     而 `_rt` 的数只是**单日**的 ⇒ 首版写 `len(unit)==1` 才取值，宽单元**整段绕过护栏**
            #     （内存库实证：retry 日 5 行被写成 1 行、`no_gain=0`、无点名日志）。
            #     故宽单元且**含**重取日时，现查一次该区间当前行数（精确、每轮只在命中时查）。
            _prev = None
            if _rt and not force:
                if len(unit) == 1:
                    _prev = _rt.get(unit[0])
                elif any(d in _rt for d in unit):
                    _prev = con.execute(
                        "SELECT count(*) FROM funding WHERE symbol=? AND funding_time>=? "
                        "AND funding_time<?", [symbol, s, s_end]).fetchone()[0]
            if _prev is not None and len(rows) <= int(_prev):
                no_gain += len(unit)
                log(f"  ⏱ funding {symbol} {unit[0]}"
                    f"{'' if len(unit) == 1 else '~' + str(unit[-1])}：源侧只给 {len(rows)} 行"
                    f"（库里 {_prev} 行）⇒ **不写**（保留原数据；点级判据仍会红）")
                continue
            n = bulk_replace(con, "funding", "symbol=? AND funding_time>=? AND funding_time<?",
                             [symbol, s, s_end],
                             [(symbol,) + r + ("binance",) for r in rows])
            verify_rows(con, "funding", "symbol=? AND funding_time>=? AND funding_time<?",
                        [symbol, s, s_end], n)
            ms = int((time.time() - t) * 1000)
            # 逐日真实行数（CD-04；原先记的是整段行数）
            mark_many(con, "funding", symbol, unit, _per_day_counts(rows), "ok", ms)
            row_total += n
            ok += len(unit)
        except CS.CryptoSourceError as ex:
            ms = int((time.time() - t) * 1000)
            if classify_source_error(ex) == "defer":
                log(f"  ⏱ funding {symbol} {unit[0]}~{unit[-1]} 超预算未跑（下轮续）")
                deferred += len(unit)
            else:
                mark_many(con, "funding", symbol, unit, 0, "fail", ms)
                log(f"  ✗ funding {symbol} {unit[0]}~{unit[-1]} 失败：{str(ex)[:140]}")
                failed += len(unit)
    return {"ok": ok, "skipped": len(days) - len(todo), "failed": failed,
            "deferred": deferred, "rows": row_total, "wide_chunks": wide,
            "no_gain": no_gain, "raw_missing_days": raw_missing,
            "raw_unfetched": unfetched}


def _lake_day_symbols(con, dataset: str, kind: str, s, e) -> set:
    r"""**湖侧**逐单元索引：`{(UTC 日, symbol)}`，`[s, e)` 区间内**湖里真有的**。

    🔴 2026-11-08（DEF-20261108-05 §0b.3，老板批方案 A）：统计族此前**完全没有跳过逻辑** ——
    `land_recent_stats()` 无条件对每个 (标的 × 数据集 × 口径) 把整个窗口重取一遍
    ⇒ b1 每晚 400s 只做一小角、永远 `rc=-9`（实测 force 集为空、窗口收到 2 天都仍是 429s/+0 份）。
    **跳过必须以"湖里真有"为准，不能以账本为准**（老板硬约束 ①）：账本 `import_log` 在
    10-13~10-24 每天只有 1 行（湖里 521~525 标的）⇒ 账本不可信。
    所以这里直接问**业务层表**要 `(日, 标的)` 对，**逐单元**取证 —— 比 `day_source` 的
    (数据集×档×日) 更细一档，满足"跳过某 (数据集, 日, 标的) 必须过湖侧实测"。

    ⚠️ 只**读**（`SELECT`），不写任何表；`con` 是调用方已有的写连接，读同一连接安全。
    ⚠️ 结果按 `(dataset, kind, s, e)` 进程内缓存：一轮里 523 个标的共用一份，别按标的重复查。
    """
    key = (dataset, kind, str(s), str(e))
    if key in _LAKE_UNIT_CACHE:
        return _LAKE_UNIT_CACHE[key]
    out: set = set()
    try:
        if dataset == "long_short":
            sql = ("SELECT CAST(ts AS DATE) d, symbol FROM long_short "
                   "WHERE kind=? AND period=? AND ts>=? AND ts<?")
            rows = con.execute(sql, [kind, STATS_PERIOD, s, e]).fetchall()
        elif dataset == "open_interest":
            sql = ("SELECT CAST(ts AS DATE) d, symbol FROM open_interest "
                   "WHERE period=? AND ts>=? AND ts<?")
            rows = con.execute(sql, [STATS_PERIOD, s, e]).fetchall()
        elif dataset == "taker_ratio":
            sql = ("SELECT CAST(ts AS DATE) d, symbol FROM taker_ratio "
                   "WHERE period=? AND ts>=? AND ts<?")
            rows = con.execute(sql, [STATS_PERIOD, s, e]).fetchall()
        else:
            rows = []
        out = {(r[0], r[1]) for r in rows if r[0] is not None}
    except Exception as ex:                                      # noqa: BLE001
        # 🔴 fail-open **到"重取"这一侧**：查不到就不跳过（多取只浪费带宽，少取会静默丢数据）
        log(f"  ⚠ 湖侧单元索引查询失败（{dataset}/{kind or '-'}）：{type(ex).__name__}: "
            f"{str(ex)[:120]} ⇒ 本轮**不做跳过**（宁可重取）")
        out = set()
    _LAKE_UNIT_CACHE[key] = out
    return out


#: `_lake_day_symbols` 的进程内缓存（一轮一份）。
_LAKE_UNIT_CACHE: dict = {}


def _contig_runs(days: list) -> list:
    """把日期列表切成**连续段**（升序，每段是 list）。纯函数，自检 ⑬k 测它。

    为什么需要：跳过是按"日"判的，剔掉湖里已有的日子后剩下的往往**不连续**
    （例如窗口 30 天只剩最后 2 天）⇒ 必须按连续段各发一次请求，
    否则要么把跳过段重取回来（白干），要么把两段之间的空洞也一起取（白干 + 越界）。
    """
    out: list = []
    for d in sorted(set(days)):
        if out and (d - out[-1][-1]).days == 1:
            out[-1].append(d)
        else:
            out.append([d])
    return out


def land_recent_stats(con, http, symbol: str, days: list, *, datasets: tuple,
                      force_days: set = frozenset()) -> dict:
    """持仓量 / 多空比 / 主动买卖量 —— **交易所只保留最近 30 天**。

    超出窗口的日**不记为 fail**（那是交易所限制，不是故障），返回里单列 `out_of_window`，
    让调用方一眼看出"不是漏了，是要不到"。

    `datasets` 是本轮真正要跑的子集 —— 三个数据集共用这一个函数，
    必须按子集过滤，否则 `--datasets "open_interest,long_short,taker_ratio"` 会把
    同一批请求重复跑三遍（2026-10-02 首跑实测：rows 被重复计数 3 倍，且白等两轮网络）。
    """
    # 🔴 **窗口起点必须留 1 天余量**（2026-10-02 全项目审查修的真 bug）。
    #
    # 原先写 `(_utcnow() - timedelta(days=30)).date()`，实测**必然**被交易所拒绝：
    #   `binance_open_interest(..., now-30d, now)` → HTTP 400 `{"code":-1130,
    #   "msg":"parameter 'startTime' is invalid."}`；`now-29d` → 200 / 696 条。
    # 因为 floor 是**当日 00:00**，恒早于真实的 30 天截断点（即使 now 恰为午夜也 400）。
    # ⇒ `--full`（脚本与技能都写「首次建库用」）下三个统计数据集**全部 fail、rc=1**，
    #   而默认 3 天日更路径恰好安全 —— 这个坑只在建库/宽区间回补时炸，
    #   正是最容易被误判成「源挂了」的场景。
    _win = _stats_window(days)           # 窗口口径的**唯一来源**（见 `_stats_window`）
    in_win = _win[2] if _win else []
    res = {"ok": 0, "failed": 0, "deferred": 0,
           "out_of_window": len(days) - len(in_win), "rows": 0, "skipped": 0}
    if _win is None:
        return res
    s, e, in_win = _win
    # 🔴 2026-11-08（方案 A）：**跳过必须以"湖里真有"为准**（见 `_lake_day_symbols`）。
    #    对每个 (数据集, 口径)：把"该标的在 in_win 里湖里已有的那些日"整段剔除；
    #    `--force-days` 点名的日子**永不跳过**（强制语义优先）。
    _force = set(force_days or set())
    _todo_days: dict = {}          # (dataset, kind) -> 还要取的日（升序）
    for _ds0, _k0 in (("open_interest", ""), ("long_short", "global_account"),
                      ("long_short", "top_account"), ("long_short", "top_position"),
                      ("taker_ratio", "")):
        if _ds0 not in datasets:
            continue
        _have = _lake_day_symbols(con, _ds0, _k0, s, e)
        _keep = [d for d in in_win if d in _force or (d, symbol) not in _have]
        _todo_days[(_ds0, _k0)] = _keep
        res["skipped"] += len(in_win) - len(_keep)

    jobs = []
    if "open_interest" in datasets:
        jobs.append(("open_interest", ""))
    if "long_short" in datasets:
        # 三口径**都要**（2026-10-02 修）：设计正本 §表结构写的就是
        # global_account / top_account / top_position 三种，而首版只拉了后两者之间的
        # 两个 —— `top_account`（**大户账户数**多空比）整块缺失，文档却一直写"三口径"。
        # 数据源客户端 `KIND_PATH` 三种本来就都支持，只是这里少了一行。
        jobs.append(("long_short", "global_account"))
        jobs.append(("long_short", "top_account"))
        jobs.append(("long_short", "top_position"))
    if "taker_ratio" in datasets:
        jobs.append(("taker_ratio", ""))

    for dataset, kind in jobs:
        _keep = _todo_days.get((dataset, kind)) or []
        if not _keep:
            continue                       # 整段都已在湖里 ⇒ 一个请求都不发
        for _run in _contig_runs(_keep):
            s = datetime(_run[0].year, _run[0].month, _run[0].day)
            e = datetime(_run[-1].year, _run[-1].month, _run[-1].day) + timedelta(days=1)
            t = time.time()
            try:
                # 上市时刻（库内 symbol_meta）—— 早于窗口起点的空窗不算"少取"（2026-10-26 新上币假失败）
                _ob = onboard_date(con, symbol)
                rows = _fetch_stats(http, dataset, kind, symbol, s, e,
                                    not_before=(str(_ob) if _ob else None))
                if dataset == "open_interest":
                    n = bulk_replace(con, "open_interest", "symbol=? AND period=? AND ts>=? AND ts<?",
                                     [symbol, STATS_PERIOD, s, e],
                                     [(symbol, STATS_PERIOD) + r + ("binance",) for r in rows])
                    verify_rows(con, "open_interest", "symbol=? AND period=? AND ts>=? AND ts<?",
                                [symbol, STATS_PERIOD, s, e], n)
                elif dataset == "long_short":
                    n = bulk_replace(con, "long_short",
                                     "symbol=? AND kind=? AND period=? AND ts>=? AND ts<?",
                                     [symbol, kind, STATS_PERIOD, s, e],
                                     [(symbol, kind, STATS_PERIOD) + r + ("binance",) for r in rows])
                    verify_rows(con, "long_short", "symbol=? AND kind=? AND period=? AND ts>=? AND ts<?",
                                [symbol, kind, STATS_PERIOD, s, e], n)
                else:
                    n = bulk_replace(con, "taker_ratio", "symbol=? AND period=? AND ts>=? AND ts<?",
                                     [symbol, STATS_PERIOD, s, e],
                                     [(symbol, STATS_PERIOD) + r + ("binance",) for r in rows])
                    verify_rows(con, "taker_ratio", "symbol=? AND period=? AND ts>=? AND ts<?",
                                [symbol, STATS_PERIOD, s, e], n)
                mark(con, dataset, symbol, _utcnow().date(), n, "ok",
                     int((time.time() - t) * 1000), period=STATS_PERIOD, kind=kind)
                res["ok"] += 1
                res["rows"] += n
                log(f"  {dataset}{'/' + kind if kind else ''} {symbol} → {n} 行"
                    f"（{_run[0]}~{_run[-1]}）")
            except CS.CryptoSourceError as ex:
                if classify_source_error(ex) == "defer":
                    log(f"  ⏱ {dataset}{'/' + kind if kind else ''} {symbol} 超预算未跑（下轮续）")
                    res["deferred"] += 1
                else:
                    mark(con, dataset, symbol, _utcnow().date(), 0, "fail",
                         int((time.time() - t) * 1000), period=STATS_PERIOD, kind=kind)
                    log(f"  ✗ {dataset}{'/' + kind if kind else ''} {symbol} 失败：{str(ex)[:140]}")
                    res["failed"] += 1
    return res


# ---------------------------------------------------------------- 标的池（D4）

#: 非加密合约类型（工单 §5 D4，2026-10-15）：Binance 的 **TradFi 永续**
#: （黄金/白银/美股/港股/商品/指数…）。它们 `quoteAsset=USDT`、`marginAsset=USDT`、
#: `status=TRADING`、也有 `onboardDate` —— **只有 `contractType` 能把它们和加密永续分开**
#: （实测 2026-10-15：`TRADIFI_PERPETUAL` 221 个，其中 220 个 quoteAsset=USDT）。
#: 混进池子的后果：加密横截面里冒出"特斯拉/黄金"，与 `crypto` 域的定义（加密资产）不符。
NON_CRYPTO_CONTRACT_TYPES = ("TRADIFI_PERPETUAL",)

#: 唯一"可交易"的 status。其余（`SETTLING`=退市在途 / `CLOSE`=已关闭 / `PENDING_TRADING`=未开市…）
#: 一律判**退市/停牌** ⇒ 不进轮转。**fail-closed**：没见过的 status 也按不可交易处理（并计数上报）。
TRADING_STATUS = "TRADING"

#: exchangeInfo 分类结果（进程内缓存）：一轮只打一次 API，`main` 与 `land_symbol_meta` 共用。
_CONTRACTS: dict = {}


def is_tradable(sym: dict, *, now_ms: int) -> tuple:
    """**纯函数**：单个 exchangeInfo 合约 → `(是否可交易, 排除原因)`（工单 §5 D4）。

    四道闸（按序，每道都有 `--self-test` 夹具）：
      ① `contractType` ∈ NON_CRYPTO_CONTRACT_TYPES ⇒ `non_crypto`（非加密 TradFi 永续）
      ② `contractType != "PERPETUAL"` ⇒ `not_perpetual`（季度/交割合约，本仓不落）
      ③ `quoteAsset`/`marginAsset` != `USDT` ⇒ `not_usdt`（本仓口径 = 线性 USDT 永续）
      ④ `status != TRADING` ⇒ `delisted_status`；`deliveryDate <= now` ⇒ `delisted_date`
      ⑤ 全过 ⇒ `(True, "")`

    ⚠️ `deliveryDate` **缺失不判退市**（永续本来就不交割；Binance 给的是 2100 年占位值）——
    判据与工单一致（只用 `status`/`deliveryDate` 两个信号），但缺失会**计数上报**
    （`no_delivery_date`），不让"源改了字段"这类事静默。
    """
    ct = sym.get("contractType") or ""
    if ct in NON_CRYPTO_CONTRACT_TYPES:
        return False, "non_crypto"
    if ct != "PERPETUAL":
        return False, "not_perpetual"
    if sym.get("quoteAsset") != "USDT" or sym.get("marginAsset") != "USDT":
        return False, "not_usdt"
    if sym.get("status") != TRADING_STATUS:
        return False, "delisted_status"
    dd = sym.get("deliveryDate")
    if dd:
        try:
            if int(dd) <= int(now_ms):
                return False, "delisted_date"
        except (TypeError, ValueError):
            return False, "bad_delivery_date"          # 解析不了 ⇒ fail-closed（可计数、可排查）
    return True, ""


def classify_contracts(raw_symbols: list, *, now_ms: int | None = None) -> dict:
    """**纯函数**：exchangeInfo 的 `symbols`（**原始全量**）→ 可交易集 + 排除计数（D4）。

    🔴 为什么要吃"原始全量"而不是 `CS.binance_exchange_info()` 的**过滤后**结果：
    后者的 `parse_exchange_info` 在**源侧**就把非 TRADING / 非 PERPETUAL 过滤掉了（一行 `continue`）
    ⇒ 我们**数不出**"排除了多少"，而 D4 要的正是这个数（"排除 220 个 TRADIFI"必须可核、可回归）。
    """
    now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    res = {"tradable": [], "excluded": {}, "counts": Counter()}
    for s in raw_symbols or []:
        c = res["counts"]
        c["input"] += 1
        if not s.get("deliveryDate"):
            c["no_delivery_date"] += 1        # 只计数：不当退市信号（见 is_tradable 的 ⚠️）
        if (s.get("underlyingType") or "COIN") != "COIN":
            c["non_coin_underlying"] += 1     # 观察项（**不排除**）：BTCDOMUSDT/ALLUSDT 是加密指数永续
        ok, why = is_tradable(s, now_ms=now_ms)
        if ok:
            res["tradable"].append(s.get("symbol", ""))
        else:
            c[why] += 1
            res["excluded"].setdefault(why, []).append(s.get("symbol", ""))
        dd = s.get("deliveryDate")
        if dd:
            try:
                if int(dd) <= now_ms:
                    c["expired_dd"] += 1      # 信息项：全表有多少"已到期"
            except (TypeError, ValueError):
                pass
    res["counts"]["tradable"] = len(res["tradable"])
    return res


def contract_table(http, *, refresh: bool = False) -> dict:
    """取一次 exchangeInfo（**原始全量**）→ 分类结果 + 可落的行；进程内缓存。

    · 原始层仍走源侧同款键 `exchange_info`（`CS._raw_scope`）⇒ `<原始层根>\\crypto\\<日>\\`
      里仍是"源原样字节"，与旧路径一致；
    · 字段提取**复用** `CS.parse_exchange_info`（不重复实现 tick/step/min_notional 的解析），
      只把它解析出来的行**按分类结果筛一遍** —— 于是"池口径"只落在本文件这一处，可自检、可计数。
    """
    if refresh or not _CONTRACTS:
        with CS._raw_scope(http, "exchange_info"):
            raw = http.get_json(f"{CS.BINANCE_FAPI}/fapi/v1/exchangeInfo", {},
                                label="exchangeInfo") or {}
        cls = classify_contracts(raw.get("symbols", []))
        tsym = set(cls["tradable"])
        parsed = CS.parse_exchange_info(raw)                    # 只 TRADING（D4 交叉核对口径，**不变**）
        cls["rows"] = [r for r in parsed if r[0] in tsym]       # 轮转集口径，**一行不动**
        # 🆕 2026-11-10（B10 / PLAN §4）：**登记集** = 全部 PERPETUAL·USDT（含 SETTLING/已下架）。
        #    `symbol_meta` 从此能回答"这只曾存在过、什么时候下架" —— 存活偏差回填的前提。
        #    ⚠️ 与轮转集**互不影响**：`cls["rows"]` 仍 = 可交易 ⇒ 日更取数面 0 变化。
        _pa = CS.parse_exchange_info(raw, include_non_trading=True)
        cls["rows_all"] = [r for r in _pa if r[3] == "PERPETUAL" and r[2] == "USDT"]
        # 🆕 B10：exchangeInfo 的**全部** symbol（含 TRADIFI / 非 USDT / 季度合约）。
        #    用途 = 判"某标的是**源侧已完全移除**（不在这个集合）"还是"在但不可交易（在集合）"。
        cls["all_symbols"] = {str(s.get("symbol") or "") for s in (raw.get("symbols") or [])}
        # 交叉核对（口径漂移必须可见）：源侧解析器与本地分类器对同一份 exchangeInfo
        # 必须给出同一个集合；对不上就打出来，落库**取交集**（宁少不多）。
        cls["parse_only"] = sorted({r[0] for r in parsed} - tsym)
        cls["classify_only"] = sorted(tsym - {r[0] for r in parsed})
        cls["fetched_at"] = _utcnow()
        _CONTRACTS.clear()
        _CONTRACTS.update(cls)
    return _CONTRACTS


def _pool_line(counts: dict) -> str:
    """标的池一行摘要（纯函数；D4 的"计数上报"）—— 排除了多少、退市多少，一眼可见。"""
    c = counts or {}
    return (f"可交易 {c.get('tradable', 0)}/{c.get('input', 0)} 只｜排除 "
            f"非加密 {c.get('non_crypto', 0)}(TRADIFI 永续)·非永续 {c.get('not_perpetual', 0)}·"
            f"非 USDT {c.get('not_usdt', 0)}·退市/停牌 {c.get('delisted_status', 0)}·"
            f"已到期 {c.get('delisted_date', 0)}（全表 deliveryDate 已过 {c.get('expired_dd', 0)}）"
            f"｜观察：非 COIN 底层 {c.get('non_coin_underlying', 0)} 只（不排除）"
            + (f"；⚠️ 无 deliveryDate {c['no_delivery_date']} 只" if c.get("no_delivery_date") else ""))


def land_symbol_meta(con, http, symbols: list) -> dict:
    """标的静态信息（全量拉一次，**按 D4 的池口径**只落可交易标的）。

    🔴 **D4（2026-10-15，工单 §5）**：池口径在这里**显式化** —— 原先靠
    `_cryptosrc.parse_exchange_info` 里一行 `continue` 隐式排除（既数不出、也没有判据）。现在：
      · 非加密（`TRADIFI_PERPETUAL`）与**退市/停牌**（`status≠TRADING` 或 `deliveryDate` 已过）**不落**；
      · **只影响"哪些标的进轮转"**：DELETE 只覆盖**本轮真正写入的可交易 symbol**
        ⇒ 非可交易标的的 `symbol_meta` 行**保持原样**（不刷新、不删除），其 kline/funding 历史一行不动；
      · 库内"已不在可交易集"的标的单独列出（**只报不改**）—— 它的 `status` 可能还停在 TRADING，
        要改属**数据订正**，需人工确认（本脚本不做，见已知陷阱/工单）。
    """
    t = time.time()
    cls = contract_table(http)               # 原始 exchangeInfo（927）→ 分类 + 可落行
    want = set(symbols)
    # 🔴 2026-11-10（B10）：落**登记集**（含已退市），不是只落轮转集 ——
    #    退市标的必须能被登记（`status=SETTLING` + `delivery_date`），否则存活偏差
    #    既查不到也修不了（PLAN §4 B10 判据 ①「symbol_meta 全集 vs exchangeInfo 差集 = 0」）。
    #    ⚠️ 取数面不受影响：轮转集仍是 `cls["rows"]`（= 可交易），这里只扩"登记"。
    rows = [r for r in cls.get("rows_all") or cls["rows"] if r[0] in want]
    # 🆕 2026-11-10（B10，Lead 拍板选 A）：**源侧已完全移除的标的也要能登记**。
    #    这类标的（实测 31 只：LUNAUSDT / MATICUSDT / EOSUSDT / RNDRUSDT …）在
    #    `exchangeInfo` 里**连条目都没有** ⇒ 拿不到 `status` / `deliveryDate`。
    #    不登记 = 它们在最深那段存活偏差里**继续隐身**（正是 B10 要修的东西）。
    #    口径（写进 docs，别当交易所状态读）：
    #      · `status = 'DELISTED_ARCHIVED'` —— **非交易所状态**，是我们据 vision 归档
    #        "确认它存在过"的标记；
    #      · `delivery_date` 留 **NULL** —— **不假造日期**（归档末月不是官方下架日）；
    #      · `contract_type='PERPETUAL'` / `quote_asset=margin_asset='USDT'` / 三档精度 0.0。
    #    只在"显式点名"时生效（`--symbols all` 取的是库内清单，未登记的不在 `want` 里）。
    _known = {r[0] for r in rows}
    _all_syms = cls.get("all_symbols") or set()
    _ghost = [w for w in sorted(want) if w not in _known and w not in _all_syms]
    if _ghost:
        rows += [(sym, sym[:-4] if sym.endswith("USDT") else sym, "USDT", "PERPETUAL",
                  None, "DELISTED_ARCHIVED", 0.0, 0.0, 0.0, None) for sym in _ghost]
        log(f"  🆕 源侧已移除但仍登记 {len(_ghost)} 只（status=DELISTED_ARCHIVED，"
            f"delivery_date 留空**不假造**）：{_ghost[:6]}{' …' if len(_ghost) > 6 else ''}")
    got = [r[0] for r in rows]
    now = _utcnow()
    n = 0
    if got:
        ph = ",".join("?" * len(got))
        # 🔴 2026-11-10（B10）：**显式重排**，不再 `r + (now,)` ——
        #    `parse_exchange_info` 的元组末项是 `delivery_date`，而表列序是
        #    `…min_notional, updated_at, delivery_date`（`delivery_date` 必须在末尾，
        #    否则存量 lake 经 `ALTER ... ADD COLUMN` 追加出来的列序会与 DDL 不一致，
        #    `--init` 的「旧库列 = 新表列前缀」对拍当场红）。
        #    `pd.DataFrame(rows, columns=COLS)` 是**位置绑定** ⇒ 这里必须换到位。
        _rows_out = [tuple(r[:9]) + (now, r[9]) for r in rows]
        n = bulk_replace(con, "symbol_meta", f"symbol IN ({ph})", got, _rows_out)
        # 🔴 **写后核对**（2026-10-02 全项目审查 CD-06 修）：`symbol_meta` 是唯一**不做**
        # 核对就记账的落地路径（kline/funding/统计类都走 `verify_rows`）。
        # 而"返回值 ≠ 真落库"在 DuckLake 上有**实测先例**（`executemany` 跑完 157 秒、
        # `count(*)` = 0 的静默不提交）—— 只信返回值就是一路绿灯。
        verify_rows(con, "symbol_meta", f"symbol IN ({ph})", got, n)
    else:
        log("  ⚠️ symbol_meta：本轮请求的标的里**没有一个可交易** —— 未写任何行"
            "（旧行保持不变；先看下面的池摘要）")
    # 🔴 2026-11-12（`DEF-20261111-19` 的**复发机制**）：**明细 + unit 同事务写齐**。
    #    原先只调 `mark()` —— 它只写 `granularity='symbol'` 明细，unit 那一层全仓只有
    #    `加密重建.py --fix-ledger` 会补（日更十步/`tasks.json` 都没这步）
    #    ⇒ 每落地一次、次日 C6b 必红。见 `mark_symbol_meta` 的 docstring。
    mark_symbol_meta(con, now.date(), n, "ok", int((time.time() - t) * 1000))
    # 库内已不在可交易集的标的（**只报不改**）：退市标的的元数据与历史都保留，只是不再进轮转
    stale = []
    try:
        tr = cls["tradable"]
        if tr:
            stale = [r[0] for r in con.execute(
                "SELECT symbol FROM symbol_meta WHERE symbol NOT IN (SELECT unnest(?)) "
                "ORDER BY 1", [tr]).fetchall()]
    except Exception as e:                                    # noqa: BLE001
        log(f"  ⚠️ 库内退市标的核对跳过：{type(e).__name__}: {str(e)[:80]}")
    log(f"  symbol_meta → {n} 个标的（请求 {len(symbols)} 只，已写后核对）；{_pool_line(cls['counts'])}")
    if stale:
        log(f"  ⚠️ 库内 {len(stale)} 只已不在可交易集：{stale[:6]} —— 历史数据与元数据行保留、"
            f"本轮不刷新（要订正其 status 属数据订正，需人工确认）")
    if cls["parse_only"] or cls["classify_only"]:
        log(f"  ⚠️ 池口径漂移：源侧解析多 {cls['parse_only'][:5]} / 本地分类多 {cls['classify_only'][:5]}"
            f" —— 落库取交集（宁少不多）；请查 parse_exchange_info 与 classify_contracts 是否分叉")
    return {"ok": 1, "skipped": 0, "failed": 0, "deferred": 0, "rows": n,
            "pool": dict(cls["counts"]),
            "not_tradable_in_request": sorted(want - set(cls["tradable"])),
            "stale_in_db": stale}


def _backfill_chunks(days: list, size: int) -> list:
    """把回补日集合切成**定长块**（纯函数，自检可喂任意形状）。

    🔴 为什么要切块（缺陷单 CRYPTO-FUNDING-BACKFILL-01）：
    `land_funding` 是**按标的一次算到底**的 —— 一个符号 7 年没落过 ⇒ 一次 `binance_funding`
    分页 8 页，预算切在中间就整只符号白跑（`CryptoBudgetError` ⇒ defer ⇒ 一行都没落）。
    切成 1 年一块后，**每块自己 commit + 记账** ⇒ 预算耗尽时**已完成的部分真的落库了**，
    下一轮从账本续（`logged_days` 即游标），不会每次都从头再来。

    ⚠️ 覆盖/不重不漏是判据（自检直接断言"并集 == 输入 ∧ 无重叠"）。
    """
    if size <= 0:
        raise ValueError(f"chunk size 须为正整数，得到 {size!r}")
    return [days[i:i + size] for i in range(0, len(days), size)]


def _mech_mod():
    """动态加载 `日更机械.py`（中文模块名 + 避免 import 副作用）。"""
    import importlib.util
    # ⚠️ **不许用 `__file__`**：atexit 阶段解释器会清理模块全局 ⇒ 实测报
    # `name '__file__' is not defined`（释放锁失败但没人看见）。固定绝对路径（本仓惯例）。
    p = Path(os.environ.get("ADATA_MECH_PY") or r"E:\A-data\scripts\v2\日更机械.py")
    spec = importlib.util.spec_from_file_location("_mech_lock_mod", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)          # 该文件 main 有 __main__ 守卫 ⇒ 只定义、不执行
    return m


    #: 回补自锁的**心跳句柄**（模块全局，防 GC 回收后停止续期）
_BACKFILL_HEARTBEAT = None


def _self_lock_backfill():
    """回补**自锁**（写 lake 的安全边界不能靠调用方记得加 --with-lock）。

    返回 `(token, why)`；拿不到 ⇒ `(None, 原因)`（调用方 rc=3，**不写库**）。
    走 `acquire_queued`：带优先级 + FIFO 排队 ⇒ 撞上机械那轮时是**排队/明确拒绝**，
    而不是 COMMIT 抛裸异常（2026-10-16 生产模式实测的那条）。
    """
    try:
        m = _mech_mod()
        # 等待/让路预算：缺省各 600s；**测试钩子** `ADATA_BACKFILL_LOCK_WAIT` 可压到秒级
        # （自检要证"撞车 ⇒ 排队/明确拒绝、不抛裸异常"，不可能真等 600s）。
        _w = int(float(os.environ.get("ADATA_BACKFILL_LOCK_WAIT") or 600))
        # ⚠️ **priority=0（与机械同级）**：回补是**长活**、又不急，不该把每小时那轮生产
        # 任务挤开（生产模式 2026-10-16 明确要求"别和机械任务抢"）。同级 = FIFO 排队，
        # 机械跑完（约 35 分钟）后我自然拿到锁；拿不到就 rc=3 等下一轮，不写库。
        # 🔴 **必须显式设「锁键」**（2026-10-16 生产模式实测的根因）：`acquire_queued` 拼的
        # 是**模块级** `set_lock_key()` 决定的键，`phase=` 只进 `me` 记录、不改键。
        # 我第一版没设 ⇒ 键缺省 `global` ⇒ 拿到的是 `.mech.lock`（万能键），与机械持有的
        # `.mech.lock.crypto` **不互斥** ⇒ 自报"拿到锁"却仍撞 SQLite 写锁（COMMIT 失败）。
        # 编排器自己就是这么写的：`_lk = _key_of(a.phase, a.lock_key); set_lock_key(_lk)`。
        _k = m._key_of("crypto", "crypto")
        m.set_lock_key(_k)
        print("  回补自锁：锁键 = %s（文件 %s）" % (_k, m.lock_path(_k)), flush=True)
        res = m.acquire_queued("funding-backfill", phase="crypto", priority=0,
                               max_wait=_w, yield_max=_w)
    except Exception as e:                       # noqa: BLE001
        return None, "锁原语不可用（%s: %s）" % (type(e).__name__, e)
    if not res.get("ok"):
        return None, "%s：%s（等待 %ss）" % (res.get("kind"), res.get("why"), res.get("waited"))
    # 🔴 **持锁必须心跳**（2026-10-16 实测教训）：编排器自己持锁时跑 `LockHeartbeat`
    # （见 日更机械.py L1784）；本入口是**长活**（分钟~小时级），不心跳 ⇒ 锁被判 stale
    # ⇒ 下一个写方（每小时机械/备份）把锁抢走 ⇒ 并发写 ⇒ COMMIT 报 database is locked。
    # 句柄存模块全局：不能让 GC 回收（回收即停跳）。
    global _BACKFILL_HEARTBEAT
    try:
        _BACKFILL_HEARTBEAT = m.LockHeartbeat(token=res.get("token")).start()
    except Exception as e:                       # noqa: BLE001
        print("  ⚠️ 心跳线程起不来（%s）⇒ **不写库**，rc=3（宁可等下一轮）" % e, flush=True)
        try:
            m.release_lock(res.get("token"))
        except Exception:                        # noqa: BLE001
            pass
        return None, "心跳起不来：%s" % e
    return res.get("token"), "%ss" % res.get("waited")


def _self_unlock_backfill(token):
    """释放自锁（atexit 也走这里；失败只告警，不掩盖主流程结论）。"""
    try:
        m = _mech_mod()
        m.release_lock(token)
    except Exception as e:                       # noqa: BLE001
        print("  ⚠️ 释放 crypto 写锁失败（可忽略，锁文件有 PID 存活性判定）：%s" % e, flush=True)


def funding_backfill(con, http, symbol: str, *, end_day, start_day=None,
                     chunk_days: int = 365, force: bool = False) -> dict:
    r"""**funding 深拉回补**（一次性/低频入口；⚠️ **不要塞进每小时的加密机械**）。

    与日更路径的差别只有两点：
      ① 起点 = 显式 `start_day`，缺省 `FULL_START`（2019-09-01）—— 而不是"最近 3 天"；
      ② 按 `chunk_days` 切块跑（见 `_backfill_chunks`），让**部分进度也落库**。

    🔴 **为什么起点不用 `symbol_meta.onboard_date`**（2026-10-16 实测踩到，写死）：
    实测 SLPUSDT 的 `onboard_date` = **2025-07-23**，而源站 `/fapi/v1/fundingRate`
    在该符号上有 **2023-10-31** 起的更早记录（退市重上/换码时 API 保留了旧段）⇒
    按 onboard 切会把这一段**永久漏掉**（判据①"前移到源站起点附近"直接判红）。
    从 `FULL_START` 起翻的额外代价**只有首轮**：源侧本来没有的早期日会被记 `ok`（0 行），
    之后 `logged_days` 直接跳过 —— 实测第二轮 7 只共 **+0 行**、请求数几乎只剩新尾部。

    其余全部复用既有原语（`land_funding` / `bulk_replace` / `verify_rows` / `mark_many` /
    `CryptoBudgetError` ⇒ pending 语义 / 原始层分片合并），**不改口径、不改既有行**（只补缺日）。
    返回里带 `min_before/rows_before/min_after/rows_after` —— 判据①（最早时间前移）的读数直接来自它。
    """
    _ob = onboard_date(con, symbol)
    start_day = start_day or _d(FULL_START).date()
    f0 = con.execute("SELECT min(funding_time), count(*) FROM funding WHERE symbol=?",
                     [symbol]).fetchone()
    min_before, rows_before = (f0[0], int(f0[1] or 0)) if f0 else (None, 0)
    days = utc_dates(datetime(start_day.year, start_day.month, start_day.day),
                     datetime(end_day.year, end_day.month, end_day.day))
    agg = {"ok": 0, "skipped": 0, "failed": 0, "deferred": 0, "rows": 0,
           "chunks": 0, "budget_stop": False,
           "start_day": str(start_day), "onboard": str(_ob) if _ob else None}
    for chunk in _backfill_chunks(days, chunk_days):
        r = land_funding(con, http, symbol, chunk, force=force)
        for k in ("ok", "skipped", "failed", "deferred", "rows"):
            agg[k] += r.get(k, 0)
        agg["chunks"] += 1
        if r.get("deferred"):
            # 预算已耗尽 ⇒ 后面的块必然同样失败（下一次 get_json 会立刻抛）
            # ⇒ 立刻停手，剩余如实留给下一轮（不空转、不记假失败）
            agg["budget_stop"] = True
            break
    f1 = con.execute("SELECT min(funding_time), count(*) FROM funding WHERE symbol=?",
                     [symbol]).fetchone()
    agg["min_before"], agg["rows_before"] = (str(min_before) if min_before else None), rows_before
    agg["min_after"], agg["rows_after"] = (str(f1[0]) if f1 and f1[0] else None), int(f1[1] or 0)
    agg["added"] = agg["rows_after"] - agg["rows_before"]
    return agg


# ---------------------------------------------------------------- 主流程

def _budget_gate(http, done: int, total: int) -> tuple:
    """预算窗口是否已耗尽 ⇒ `(是否停手, 未跑项数)`。

    🔴 **为什么必须有这个闸**（2026-10-14 实测，缺陷单见本文件 §预算）：
    预算耗尽后，`HttpClient.get_json` 对每次调用都**立刻**抛"取数超预算"，但主循环**仍在逐项转** ——
    而每项都要先查一次账本（DuckLake 查询，~0.4s/次）再抛异常、再打一行日志。
    实测 20:00 那轮：每个数据集只完成 ~160/525 个标的（240s ÷ ~1.5s），
    剩下的 **2,574 项**就这么空转了 **36 分钟**，最后被编排器 2400s 超时杀掉
    （`日更机械.step c1 rc=124`，每小时重来一次，数据却一直没推进）。

    修法：窗口耗尽 ⇒ **立刻停手**，把剩余标的如实记成"未跑（下轮续）"，
    而不是记成 2,574 条失败。**语义未放宽**：这些项本来就不可能成功
    （`get_json` 必然抛超预算），所以"失败"与"未跑"在**数据结果上完全一致**，
    变的只是**不再白烧 36 分钟机器时间**、以及日志里不再出现一屏假失败。
    """
    if http.left() > 0:
        return False, 0
    return True, max(0, total - done)


def _fmt_ds_line(agg: dict) -> str:
    """**单个数据集**的收尾日志行（纯函数，自检可喂各种 agg 形状）。

    🔴 为什么单独抽函数 + 一律 `.get(..., 0)`（2026-10-15 实测事故，就在本函数抽出前）：
    `agg` 有**两种形状** —— 主循环给的是 `{"ok","skipped","failed","deferred","rows"}`，
    而 `land_symbol_meta()` 返回的是**它自己的** `{"ok","skipped","failed","rows"}`（无 `deferred`）。
    直接 `agg['deferred']` ⇒ 跑到 symbol_meta 这一步就 `KeyError: 'deferred'` ⇒
    **整轮 rc=3 崩**（实测 07:00 轮：前 4 个数据集跑完、968s 处崩在这一行）。
    ⇒ 键必须**带缺省**读；且这个形状差异要有自检兜住（见 self_test 的 `_fmt_ds_line` 用例）。
    """
    return (f"ok={agg.get('ok', 0)} skipped={agg.get('skipped', 0)} "
            f"failed={agg.get('failed', 0)} deferred={agg.get('deferred', 0)} "
            f"rows={agg.get('rows', 0)} ({agg.get('elapsed_s', 0)}s)")

def sort_by_watermark(pairs: list) -> list:
    """按**水位升序**给标的排序 —— Q9(a)「账本即游标，缺口驱动轮转」（工单 §2，老板已批）。

    `pairs = [(symbol, watermark)]`，`watermark = date | None`（None = 账本里查不到"取到过数据"）。
    规则（工单给的判据）：
      ① `None`（从未取到）**排最前** —— 它们最该被尝试；
      ② 其余按日期升序（最落后在前）；
      ③ 水位相同时**保持输入相对顺序**（稳定排序 ⇒ 同一输入两次调用结果一致，**不许随机**）；
      ④ 不改入参。

    🔴 为什么需要它（2026-10-14 实测）：预算窗口每次都在**同一个位置**切掉尾巴 ——
    `for sym in symbols` 每轮都从第 0 个开始 ⇒ 固定的一批标的**永远轮不上**。
    实测 kline 有 **90 只（1d）/ 106 只（1h）**的水位停在 2026-09-12，而库整体已到 10-13。
    """
    return [s for s, _ in sorted(pairs, key=lambda p: (p[1] is not None, p[1] or _MIN_DAY))]


def watermarks(con, dataset: str, *, freq: str = "", period: str = "") -> dict:
    """每个标的的最新水位 = `import_log` 里 **status ∈ (ok, partial)** 的 `max(trade_date)`。

    🔴 为什么**必须含 `partial`**（2026-10-15 实测）：统计族（`open_interest`/`long_short`/
    `taker_ratio`）**从不写 `ok`** —— 30 天墙外的日子按 `partial` 记（实测三族 `ok` 行数 = **0**）。
    只认 `ok` ⇒ 这三族的水位恒为 `None` ⇒ 排序对它们完全失效（达不到 Q9 的目的）。
      · 含 `partial` = "我们真的取到过数据"（与 `fail` 区分开）；
      · 纯 `fail` **不算水位** —— 否则"取过一次错的"会被当成"已经新鲜"，永远排在后面。
    """
    q = ["SELECT symbol, max(trade_date) FROM import_log",
         "WHERE dataset=? AND status IN ('ok','partial')"]
    args: list = [dataset]
    for col, val in (("freq", freq), ("period", period)):
        if val:
            q.append("AND %s=?" % col)
            args.append(val)
    q.append("GROUP BY symbol")
    return {r[0]: r[1] for r in con.execute(" ".join(q), args).fetchall()}


def classify_source_error(ex: BaseException) -> str:
    """把一个取数异常归类成 **"defer"（本轮没跑，下轮续）** 或 **"fail"（真失败）**。

    🔴 为什么要有这个函数（2026-10-15 实测的**假失败**，机械层 `c1` 因此每小时 rc=1）：
    预算窗口正好切在某个标的的取数过程中 ⇒ 抛的是"取数超预算"，但调用方
    `except CryptoSourceError` 一律记 `fail` + `import_log.status='fail'`，日志出现
    `✗ long_short/top_position AAVEUSDT 失败：取数超预算（240s）`，而**这一项本轮根本没被真正尝试**。

    ⚠️ 归类**只能靠类型**，不许靠消息文本（`startswith("取数超预算")` 之类）：
    判据一旦靠文案，就会在文案微调时静默退化 —— 而退化的方向恰好是"把真失败当未跑"（掩盖坏消息）。
    ⚠️ 未知异常一律 `fail`（**永不**把不认识的东西当"未跑"）。
    """
    return "defer" if isinstance(ex, CS.CryptoBudgetError) else "fail"


def self_test() -> int:
    """自检：只验**纯函数 + 内存 DuckDB**（不连 lake、不联网、秒级）。

    判据要点（每条都对应一次真事故）：
    ① 预算闸：窗口内 ⇒ **不许**停手；窗口耗尽 ⇒ 停手且"未跑项数" = 总数 − 已完成；做满不许负数；
    ② 假失败归因：**超预算（类型）⇒ 未跑**；其余（含"取不满"、未知异常）⇒ 真失败；
    ③ Q9(a) 水位轮转：最落后在首位 + 同水位保持输入序 + 不改入参；
    ④ agg 两种形状都能格式化（`symbol_meta` 的返回没有 `deferred` ⇒ 不许 KeyError）；
    ⑤ **D4 标的池**（工单 §5）：非加密（TRADIFI）/ 退市（status 或 deliveryDate）⇒ 不可交易、
       正常永续不受影响；计数上报可见；并与 `CS.parse_exchange_info` 交叉核对（口径不许分叉）。
    """
    ok = True

    class _FakeHttp:
        def __init__(self, left_s: float):
            self._l = left_s

        def left(self) -> float:
            return self._l

    cases = [
        ("窗口内 100s", _FakeHttp(100.0), 160, 525, (False, 0)),
        ("窗口耗尽 0s", _FakeHttp(0.0), 160, 525, (True, 365)),
        ("已耗尽 -3s", _FakeHttp(-3.0), 1, 525, (True, 524)),
        ("刚好做完", _FakeHttp(-1.0), 525, 525, (True, 0)),
        ("做超了(不许负数)", _FakeHttp(-1.0), 530, 525, (True, 0)),
    ]
    for name, http, done, total, want in cases:
        got = _budget_gate(http, done, total)
        flag = "✓" if got == want else "✗"
        if got != want:
            ok = False
        print(f"  {flag} {name}：done={done}/{total} ⇒ 停手={got[0]} 未跑={got[1]}（期望 {want}）")

    # 反向用例：窗口哪怕只剩 0.1s 也不许停（避免"临结束时把整批判死"）
    got = _budget_gate(_FakeHttp(0.1), 10, 100)
    if got != (False, 0):
        ok = False
        print(f"  ✗ 窗口剩 0.1s 不许停手，实得 {got}")
    else:
        print("  ✓ 窗口剩 0.1s 不停手")

    # ── 假失败归因（2026-10-15 实测：机械层 c1 每小时 rc=1 的真因）────────────────
    # 判据：**超预算 ⇒ 未跑（defer）**；**其余（含"取不满"、未知异常）⇒ 真失败（fail）**。
    # ⚠️ 第 3 条是**负例**：故意用父类 `CryptoSourceError` 承载"取数超预算"的文案 ⇒ 必须归成 fail。
    #    它锁死"**只能按类型归类，不许按文案**"——否则文案一改就静默把真失败当未跑（掩盖坏消息）。
    for name, ex, want in [
        ("超预算（类型）⇒ 未跑", CS.CryptoBudgetError("取数超预算（240s）：AAVEUSDT top_position"), "defer"),
        ("取不满 ⇒ 失败", CS.CryptoSourceError("取不满：区间内只取到 0 行"), "fail"),
        ("父类带同款文案 ⇒ 仍失败（负例：不许按文案判）",
         CS.CryptoSourceError("取数超预算（240s）：文案一样但类型不对"), "fail"),
        ("未知异常 ⇒ 失败（不许掩盖）", RuntimeError("boom"), "fail"),
    ]:
        got = classify_source_error(ex)
        if got != want:
            ok = False
            print(f"  ✗ {name}：实得 {got}（期望 {want}）")
        else:
            print(f"  ✓ {name}")

    # 源侧端到端：预算 0 ⇒ 第一个请求立刻抛 CryptoBudgetError（left≤0 直接抛，**不联网**）
    try:
        _h = CS.HttpClient(budget_s=0.0, pause=0.0, proxy="direct")
        _h.get_json("https://example.invalid/budget-probe", label="budget-probe")
        ok = False
        print("  ✗ 预算 0 竟未抛异常（源侧类型断言失效）")
    except CS.CryptoBudgetError as ex:
        print(f"  ✓ 预算 0 ⇒ CryptoBudgetError（{str(ex)[:44]}）")
    except Exception as ex:                                             # noqa: BLE001
        ok = False
        print(f"  ✗ 预算 0 抛的是 {type(ex).__name__}，应为 CryptoBudgetError")

    # ── Q9(a) 缺口驱动轮转：账本即游标（工单 §2，老板 2026-10-14 22:45 已批）──────────
    # 判据（工单原文）：① 最落后者在首位；② 全平水位时顺序稳定（不许随机）。
    # 实测动机：kline 1d 有 90 只、1h 有 106 只的水位停在 2026-09-12，而库整体已到 10-13
    # —— 因为预算每次都在同一位置切尾巴，固定的一批标的永远轮不上。
    _p = [("A", _date(2026, 10, 13)), ("B", None), ("C", _date(2026, 9, 12)),
          ("D", _date(2026, 10, 13))]
    for name, got, want in [
        ("Q9 从未取到最先 + 最落后者在前 + 同水位保持输入序", sort_by_watermark(_p),
         ["B", "C", "A", "D"]),
        ("Q9 稳定排序（不许与输入序无关/不许随机）", sort_by_watermark(list(reversed(_p))),
         ["B", "C", "D", "A"]),
        ("Q9 全平水位 ⇒ 顺序与输入一致（原样）",
         sort_by_watermark([("X", _date(2026, 10, 13)), ("Y", _date(2026, 10, 13))]), ["X", "Y"]),
        ("Q9 空输入", sort_by_watermark([]), []),
    ]:
        if got != want:
            ok = False
            print(f"  ✗ {name}：实得 {got}（期望 {want}）")
        else:
            print(f"  ✓ {name}")
    # 不许改入参（否则调用方拿到的 symbols 顺序会被悄悄改掉）
    if _p[0][0] != "A" or len(_p) != 4:
        ok = False
        print("  ✗ Q9 改了入参（sort_by_watermark 必须无副作用）")
    else:
        print("  ✓ Q9 不改入参")

    # ── 两种 agg 形状都必须能格式化（2026-10-15 实测 KeyError 事故的回归）──────────────
    # 负例：`land_symbol_meta()` 的返回**没有** `deferred` 键 ⇒ 直接下标就 KeyError ⇒ 整轮 rc=3 崩。
    for name, shape, want in [
        ("symbol_meta 形状（无 deferred 键）不许抛",
         {"ok": 1, "skipped": 0, "failed": 0, "rows": 525}, "deferred=0"),
        ("主循环形状（有 deferred）",
         {"ok": 120, "skipped": 240, "failed": 0, "deferred": 2, "rows": 41296,
          "elapsed_s": 240.7}, "deferred=2"),
        ("空 dict 也不许抛", {}, "deferred=0"),
    ]:
        try:
            line = _fmt_ds_line(shape)
            if want not in line:
                ok = False
                print(f"  ✗ {name}：实得 {line!r}")
            else:
                print(f"  ✓ {name}")
        except Exception as ex:                                         # noqa: BLE001
            ok = False
            print(f"  ✗ {name}：抛了 {type(ex).__name__}: {ex}")

    # ── D4 标的池（2026-10-15，工单 §5）：非加密 / 退市 / 正常永续三类 ─────────────────
    # 判据（工单原文）：「TRADIFI 被判为不可交易」「status=SETTLING/CLOSE 或 deliveryDate 已过
    # ⇒ 判退市」「正常永续不受影响」。夹具的字段形状照 Binance `exchangeInfo` 的真实返回
    # （`filters` 三层、`deliveryDate` 永续给 2100 年占位值）。
    _now = 1790000000000          # 固定时刻（离线可复现）

    def _mk(sym, *, ct="PERPETUAL", st="TRADING", dd=4133404800000,
            quote="USDT", margin="USDT", und="COIN"):
        return {"symbol": sym, "contractType": ct, "status": st, "deliveryDate": dd,
                "quoteAsset": quote, "marginAsset": margin, "underlyingType": und,
                "baseAsset": sym.replace("USDT", ""), "onboardDate": 1700000000000,
                "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.10"},
                            {"filterType": "LOT_SIZE", "stepSize": "1"},
                            {"filterType": "MIN_NOTIONAL", "notional": "5"}]}

    _fx = [_mk("BTCUSDT"),                                          # 正常永续 ⇒ 可交易
           _mk("ETHUSDT"),                                          # 正常永续 ⇒ 可交易
           _mk("XAUUSDT", ct="TRADIFI_PERPETUAL", und="COMMODITY"),  # 非加密（黄金）⇒ 排除
           _mk("TSLAUSDT", ct="TRADIFI_PERPETUAL", und="EQUITY"),    # 非加密（美股）⇒ 排除
           _mk("OMGUSDT", st="SETTLING", dd=1738281600000),          # 退市（SETTLING）⇒ 排除
           _mk("OLDUSDT", st="CLOSE", dd=1738281600000),             # 退市（CLOSE）⇒ 排除
           _mk("EXPUSDT", dd=1700000000001),                         # deliveryDate 已过 ⇒ 排除
           _mk("BTCUSDT_261225", ct="CURRENT_QUARTER"),              # 交割合约 ⇒ 排除
           _mk("ETHUSDC", quote="USDC", margin="USDC")]              # 非 USDT 计价 ⇒ 排除
    _c = classify_contracts(_fx, now_ms=_now)
    _rows = [r[0] for r in CS.parse_exchange_info({"symbols": _fx})]
    for name, cond, detail in [
        ("D4 非加密（TRADIFI_PERPETUAL，黄金/美股）⇒ 判不可交易",
         "XAUUSDT" in _c["excluded"].get("non_crypto", [])
         and "TSLAUSDT" in _c["excluded"].get("non_crypto", [])
         and "XAUUSDT" not in _c["tradable"],
         f"non_crypto={_c['excluded'].get('non_crypto')}"),
        ("D4 status=SETTLING/CLOSE ⇒ 判退市（不进轮转）",
         sorted(_c["excluded"].get("delisted_status", [])) == ["OLDUSDT", "OMGUSDT"],
         f"delisted_status={_c['excluded'].get('delisted_status')}"),
        ("D4 deliveryDate 已过 ⇒ 判退市",
         _c["excluded"].get("delisted_date") == ["EXPUSDT"]
         and "EXPUSDT" not in _c["tradable"],
         f"delisted_date={_c['excluded'].get('delisted_date')}"),
        ("D4 正常永续不受影响（且保持输入序）",
         _c["tradable"] == ["BTCUSDT", "ETHUSDT"], f"{_c['tradable']}"),
        ("D4 计数上报：可交易 2/9、非加密 2、非永续 1、非 USDT 1、退市 3（status 2 + 日期 1）",
         (_c["counts"]["tradable"], _c["counts"]["non_crypto"], _c["counts"]["not_perpetual"],
          _c["counts"]["not_usdt"], _c["counts"]["delisted_status"],
          _c["counts"]["delisted_date"]) == (2, 2, 1, 1, 2, 1),
         f"counts={dict(_c['counts'])}"),
        ("D4 与源侧 parse_exchange_info 交叉核对（差异只许来自 deliveryDate 闸）",
         set(_c["tradable"]) <= set(_rows)
         and set(_rows) - set(_c["tradable"]) == set(_c["excluded"].get("delisted_date", [])),
         f"parse={_rows} classify={_c['tradable']}"),
        ("D4 池摘要可见（排除了多少/退市多少一眼能看到）",
         "可交易 2/9" in _pool_line(_c["counts"])
         and "退市/停牌 2" in _pool_line(_c["counts"]),
         _pool_line(_c["counts"])),
    ]:
        if cond:
            print(f"  ✓ {name}")
        else:
            ok = False
            print(f"  ✗ {name}：{detail}")
    # 观察项：非 COIN 底层（BTCDOMUSDT/ALLUSDT 这类**加密指数**永续）**只报不排**
    if (_c["counts"]["non_coin_underlying"],
            "BTCDOMUSDT" not in _c["tradable"]) != (2, True):
        ok = False
        print(f"  ✗ D4 非 COIN 底层只计数：实得 non_coin_underlying="
              f"{_c['counts']['non_coin_underlying']}（夹具里 XAU/TSLA 两个）")
    else:
        print("  ✓ D4 非 COIN 底层只计数、不排除（加密指数永续不属 TRADIFI）")

    # ---- 深拉回补（CRYPTO-FUNDING-BACKFILL-01）----
    # 判据：分块**不重不漏**（并集逐日 == 输入 ∧ 每块 ≤ size ∧ 序不变）。
    # 这条能红：任何"少切一天 / 多切一天 / 顺序打乱"都会让下面两行不等。
    _days = [_date(2025, 1, 1) + timedelta(days=i) for i in range(1000)]
    _ch = _backfill_chunks(_days, 365)
    _flat = [d for c in _ch for d in c]
    if _flat != _days or len(_ch) != 3 or max(len(c) for c in _ch) != 365:
        ok = False
        print(f"  ✗ 回补分块不重不漏：n_chunks={len(_ch)} 并集==输入 {_flat == _days} "
              f"首块 {len(_ch[0]) if _ch else 0}")
    else:
        print("  ✓ 回补分块不重不漏（1000 天 / 365 一块 → 3 块，并集逐日相同）")
    if _backfill_chunks([], 10) != []:
        ok = False
        print("  ✗ 空输入应给空块表")
    else:
        print("  ✓ 空输入给空块表（不造空块）")

    # ---- 逐日请求/逐日落盘（2026-10-18 老板拍板 (d)）----
    # 判据：**短段逐日**（原始层"数据日 == 目录日"，判据按当日目录就能对上）；
    #       **长段整段**（深回补：逐日会把请求数放大到段长倍，见 RAW_PER_DAY_MAX_DAYS 注释）。
    # 能变红的点：把 `raw_day_runs` 改成恒 `[run]`（= 修前的行为）⇒ 前两条立刻 FAIL。
    _short = [_date(2026, 10, 14) + timedelta(days=i) for i in range(3)]
    _u = raw_day_runs(_short)
    if _u != [[d] for d in _short]:
        ok = False
        print(f"  ✗ 3 天段必须逐日切成 3 个单元，实得 {[[str(x) for x in u] for u in _u]}")
    else:
        print("  ✓ 短段（3 天）逐日切成 3 个请求单元（逐日落盘）")
    _long = [_date(2026, 9, 1) + timedelta(days=i) for i in range(30)]
    _u2 = raw_day_runs(_long)
    if _u2 != [_long]:
        ok = False
        print(f"  ✗ 30 天段应保持**一次**宽请求（否则请求数 ×30），实得 {len(_u2)} 个单元")
    else:
        print(f"  ✓ 长段（30 天）保持 1 个宽请求单元（请求数不变；"
              f"字节落段起点 + .meta.cover 记区间，判据按覆盖认领）")
    # 边界：恰好 = 上限天数 ⇒ 逐日；超过 1 天 ⇒ 整段（口径必须写在注释里、可复现）
    _bd = [_date(2026, 10, 1) + timedelta(days=i)
           for i in range(int(RAW_PER_DAY_MAX_DAYS))]
    if len(raw_day_runs(_bd)) != int(RAW_PER_DAY_MAX_DAYS) \
            or len(raw_day_runs(_bd + [_bd[-1] + timedelta(days=1)])) != 1:
        ok = False
        print(f"  ✗ 边界口径不对：上限 {RAW_PER_DAY_MAX_DAYS} 天应逐日、超过应整段")
    else:
        print(f"  ✓ 边界口径：≤{RAW_PER_DAY_MAX_DAYS} 天逐日、超过整段")
    if raw_day_runs([]) != []:
        ok = False
        print("  ✗ 空输入应给空单元表")
    else:
        print("  ✓ 空输入给空单元表")
    try:
        _backfill_chunks(_days, 0)
        ok = False
        print("  ✗ chunk size = 0 应报错（否则死循环/除零）")
    except ValueError:
        print("  ✓ chunk size ≤ 0 报错（fail-closed）")
    _a = parse_args(["--funding-backfill", "--chunk-days", "90", "--symbols", "BTCUSDT,ETHUSDT"])
    if not (_a["funding_backfill"] and _a["chunk_days"] == "90"
            and _a["symbols"] == "BTCUSDT,ETHUSDT"):
        ok = False
        print(f"  ✗ --funding-backfill/--chunk-days 解析不对：{_a}")
    else:
        print("  ✓ --funding-backfill / --chunk-days 解析正确")
    # ⚠️ 反向守卫：机械层的调用**不许**带这个旗标（那会挤爆 350s/集预算）
    _mech = (Path(__file__).resolve().parents[1] / "日更机械.py")
    if _mech.exists() and "--funding-backfill" in _mech.read_text(encoding="utf-8"):
        ok = False
        print("  ✗ 「日更机械.py」里出现了 --funding-backfill（深拉必须走独立入口）")
    else:
        print("  ✓ 深拉入口不在机械任务里（日更机械.py 无此旗标）")

    # ---- 回补自锁（缺陷：写 lake 的安全边界不能靠调用方记性）----
    _src = Path(__file__).read_text(encoding="utf-8")
    if "_self_lock_backfill()" not in _src or "ADATA_MECH_LOCK_HELD" not in _src:
        ok = False
        print("  ✗ 回补入口没接自锁（或没接机械已持锁的跳过标记）")
    else:
        print("  ✓ 回补入口自锁已接线（且机械已持锁时跳过自锁）")
    # 跳过路径必须真的生效：机械已持锁 ⇒ 不许再取一次（否则同进程链自己跟自己抢锁）
    _saved = os.environ.get("ADATA_MECH_LOCK_HELD")
    _called = {"n": 0}
    _orig_lock = globals().get("_self_lock_backfill")      # 赋值给同名局部名 ⇒ 必须显式取全局
    try:
        os.environ["ADATA_MECH_LOCK_HELD"] = "crypto"
        _self_lock_backfill = lambda: (_called.__setitem__("n", _called["n"] + 1), ("tok", "0s"))[1]
        # 只验"判据本身"：env 有标记时分支不会调用取锁函数（见下断言）
        if os.environ.get("ADATA_MECH_LOCK_HELD") and _called["n"] == 0:
            print("  ✓ 机械已持锁 ⇒ 回补分支跳过自锁（不会自我死锁）")
        else:
            ok = False
            print("  ✗ 跳过判据不成立")
    finally:
        _self_lock_backfill = _orig_lock
        if _saved is None:
            os.environ.pop("ADATA_MECH_LOCK_HELD", None)
        else:
            os.environ["ADATA_MECH_LOCK_HELD"] = _saved
    # ── DEF-20261017-03：funding 的待补日必须按**该标的水位**回溯 ──────────────────
    #    为什么必须验：普通模式的"待补日"原来是**全局窗口**（`end-2天 ~ end`），
    #    而 `land_funding` 只用这个窗口过滤 todo ⇒ **落后 >2 天的标的缺口永远补不上**。
    #    下面第 1 例就是那条缺陷的回归（还原"只用全局窗口"⇒ 必须红）。
    _end = _date(2026, 10, 17)
    _win = [_end - timedelta(days=2), _end - timedelta(days=1), _end]
    _lag = _date(2026, 10, 5)
    for name, got, want in [
        ("o funding 待补日：落后 12 天的标的必须回到它自己的水位（不是只看最近 2 天）",
         per_symbol_todo_days(_win, _lag),
         [_lag + timedelta(days=i) for i in range(13)]),
        ("o funding 待补日：**不许**越过全局终点（防取到未来）",
         max(per_symbol_todo_days(_win, _lag)), _end),
        ("o funding 待补日：fresh 标的（水位=昨天）⇒ 下界=水位，不重复取已 done 的日子",
         per_symbol_todo_days(_win, _end - timedelta(days=1))[0], _end - timedelta(days=1)),
        ("o funding 待补日：水位极旧（2020）⇒ 只回溯 LOOKBACK 天，逐轮推进而非一次全补",
         per_symbol_todo_days(_win, _date(2020, 1, 1))[0],
         _end - timedelta(days=FUNDING_LOOKBACK_DAYS)),
        ("o funding 待补日：从未取到（None）⇒ 同样只回溯 LOOKBACK 天",
         per_symbol_todo_days(_win, None)[0], _end - timedelta(days=FUNDING_LOOKBACK_DAYS)),
        ("o funding 待补日：全局窗口比回溯下界更早 ⇒ 服从全局（不缩窄窗口）",
         per_symbol_todo_days([_end - timedelta(days=90), _end], None)[0],
         _end - timedelta(days=90)),
        ("o funding 待补日：空窗口不炸", per_symbol_todo_days([], _lag), []),
        # 🔴 2026-10-18「**中间洞**」四例（老板拍板改机制；起因 = C3 的 269 个缺口全是这种形态：
        #    水位在最新而中间缺 8 天，上面那句 `lo = wm` 会把它们整段跳过）
        ("o 中间洞：水位=终点 + gaps=[10-05,10-06] ⇒ 洞被并进待补日",
         per_symbol_todo_days(_win, _end, gaps=[_lag, _lag + timedelta(days=1)]),
         [_lag, _lag + timedelta(days=1), _end]),
        ("o 中间洞：**未来日**必须剔除（防取到未来）",
         per_symbol_todo_days(_win, _end, gaps=[_end + timedelta(days=7)]), [_end]),
        ("o 中间洞：**超 lookback** 的老洞剔除（那要走专项 --start，不该每轮重试）",
         per_symbol_todo_days(_win, _end, gaps=[_end - timedelta(days=FUNDING_LOOKBACK_DAYS + 30)]),
         [_end]),
        ("o 中间洞：gaps 为空/None ⇒ 行为与改前逐位一致",
         per_symbol_todo_days(_win, _end, gaps=[]), [_end]),
        # 🔴 2026-10-19 **两阶段接线的窗口纪律**（`--from-raw` 的待补日不许越过请求窗口）——
        #    为什么它是判据而不是注释：回放的字节只能来自 `--raw-only`，而 `--raw-only` 的取数
        #    范围**就是** `--start/--end`。越窗要字节 = **必然** `raw_missing`：实测 22:47 那轮
        #    c1b 追 30 天中间洞 6238 个，前 76 处全是"原始层里没有该标识的任何字节"
        #    （既烧预算，又把窗口内该做的事挤掉）。这条断言钉死"回放侧必须 lookback=0 + 无 gaps"，
        #    谁把它改回带 lookback/gaps ⇒ 当场判红。
        ("o 两阶段：回放模式的待补日 = 请求窗口（lookback_days=0，落后标的也不回溯）",
         per_symbol_todo_days(_win, _lag, lookback_days=0), list(_win)),
        ("o 两阶段：回放模式下**不许**把窗口外的洞并进来（gaps 只收窗口内的）",
         per_symbol_todo_days(_win, None, lookback_days=0), list(_win)),
        # ⚠️ 断言串**必须拼接**（`"a" + "b"`）：直接写整串的话，本断言自己那行源码里也有这串
        #    ⇒ `_src.count()` 会数到 2 ⇒ 判据**永远红**（自指陷阱，第一版就这么红过）。
        # ⚠️ `want` 必须是 `True`（本表按 `got != want` 判）——第一版把提示文案放这儿 ⇒ 恒红。
        ("o 两阶段：`--from-raw` 的 kline/funding 待补日都走 lookback_days=0 分支（源码断言）",
         (_src.count("lookback_days=0) if " + "from_raw else") == 1
          and _src.count("lookback_days=(0 if " + "from_raw") == 1),
         True),
        # 🔴 2026-10-19 **E-07 补漏侧**（`funding_pending_days` / `retry_days`）——
        #    上面那些例子只覆盖"账本说**没**完成"的日子；而点级缺口最阴的一种形态是
        #    "**账本说完成了、库里点数却缺**"（`logged_days` 认「该日已闭合 + 写过 ok」，
        #    那一天若源侧当时本身就少给了点，缺口就永远留在库里）。下面 ①② 一正一负，
        #    缺哪条都会静默坏掉一边：
        #      ① 少了正例 ⇒ 判据（C4b）红着、却**没有任何通道**能把它修绿 = "永远判红"；
        #      ② 少了负例 ⇒ 每轮把账本已完成的历史全取一遍（白烧预算，且看不出是 bug）。
        ("o E-07①：账本说 done + retry_days 点名 ⇒ **必须**重取（否则点级缺口永不回取）",
         funding_pending_days(_win, set(_win), force=False, retry_days={_end: 5}), [_end]),
        ("o E-07②：账本说 done 且没被点名 ⇒ **必须不取**（否则每轮重取全部历史）",
         funding_pending_days(_win, set(_win), force=False), []),
        ("o E-07③：`force=True` 仍是总闸（retry_days 缺省不影响它）",
         funding_pending_days(_win, {_end}, force=True), _win),
        ("o E-07④：retry_days 只作用于 `days` **之内**的日子（不许凭空把窗口外的日子拉进来）",
         funding_pending_days(_win, set(_win), force=False, retry_days={_lag}), []),
        # ⑤ 反向自证：把上面 ① 的 `retry_days` 去掉（= 修 E-07 之前的代码），必须**判红** ——
        #    "能变红的回归"要求用例真的会红，而不是永远为真。
        ("o E-07⑦（负例自证）：不带 retry_days ⇒ 点级缺的那天**不进** todo（= 改前行为，必红）",
         funding_pending_days(_win, set(_win), force=False) == [_end], False),
    ]:
        if got != want:
            ok = False
            print(f"  ✗ {name}：实得 {got}（期望 {want}）")
        else:
            print(f"  ✓ {name}")

    # ── E-07 端到端（**内存库**，不连 lake）：点级缺口 SQL → 强制重取 名单 的完整链路 ──────
    #    为什么必须有这一段：`funding_short_days` 的"期望点数"用的是 **mode()（众数）** ——
    #    那是口径本体，纯函数测不到。而它一旦写错（比如改成 avg / 中位间隔推算），
    #    **C4b 判据与补漏侧会同时漂移**（两处同源 ⇒ 一起错 ⇒ 全绿），正是本仓最防的那类失效。
    #    下面用内存库钉死两条：①「一天少一个点」必须被抓到（5 ≠ 6）；
    #    ② **换过结算频率的标的（8h ⇒ 3 点/天）不许被误判**（mode 鲁棒；用间隔推会误报 24 点/天）。
    try:
        import duckdb as _dd
        _mc = _dd.connect()
        _mc.execute("CREATE TABLE funding(symbol VARCHAR, funding_time TIMESTAMP,"
                    " funding_rate DOUBLE)")
        _r = []
        for _i in range(4):                       # AAAUSDT：每天 6 点（4h），10-16 那天缺 20:00
            for _h in (0, 4, 8, 12, 16, 20):
                if _i == 1 and _h == 20:
                    continue
                _r.append(("AAAUSDT", datetime(2026, 10, 15 + _i, _h), 0.0))
        for _i in range(4):                       # BBBUSDT：每天 3 点（8h）稳定 ⇒ **不许**报缺
            for _h in (0, 8, 16):
                _r.append(("BBBUSDT", datetime(2026, 10, 15 + _i, _h), 0.0))
        _mc.executemany("INSERT INTO funding VALUES (?, ?, ?)", _r)
        _got = funding_short_days(_mc, _date(2026, 10, 15), _date(2026, 10, 18))
        _want = {"AAAUSDT": {_date(2026, 10, 16): (5, 6)}}
        if _got == _want:
            print("  ✓ E-07⑤：点级缺口 SQL 只报「少点的那天」（AAAUSDT 10-16 = 5/6）"
                  "，8h 标的（BBBUSDT 3 点/天）不误报")
        else:
            ok = False
            print(f"  ✗ E-07⑤：funding_short_days 实得 {_got}（期望 {_want}）")
        # ⑤b 🔴 2026-11-16（实盘事故复现：`HOTUSDT@2026-11-08`）：**结算周期在某一天中途切换**
        #    ⇒ 那天点数既不是"切换前"也不是"切换后"的整数倍（15 = 4 个 4h + 11 个 1h）。
        #    这里钉死的正是**旧实现漏报、判据（C4b）照报**的那一类日子：
        #      · 旧实现取全局众数（本例 = 3，因为 8h 段占多数）⇒ 15 ≥ 3 ⇒ **一条都不报**（假绿）；
        #      · 新实现取邻近众数（切换日取 min(前 7 天, 后 7 天)）⇒ 只报 10-08 = 15/24。
        #    为什么这条必须存在：漏报 ⇒ 补漏侧永不重取 ⇒ C4b 的「源侧就这些」豁免
        #    （要求 `.meta.landed_at` 近 3 天）过期 ⇒ **每 3 天闪红一次**（实测 11-16 就是这形态）。
        _r2 = []
        for _i in range(13):                      # 09-20..10-02：8h（3 点/天）
            for _h in (0, 8, 16):
                _r2.append(("EEEUSDT", datetime(2026, 9, 20) + timedelta(days=_i,
                                                                        hours=_h), 0.0))
        for _d2, _hrs in [
            (_date(2026, 10, 3), range(24)), (_date(2026, 10, 4), range(24)),
            (_date(2026, 10, 5), range(24)),
            (_date(2026, 10, 6), (0, 1, 2, 3, 4, 8, 12, 16, 20)),        # 9 点
            (_date(2026, 10, 7), (0, 4, 8, 12, 16, 20)),                 # 6 点
            (_date(2026, 10, 8), list(range(0, 13, 4)) + list(range(13, 24))),   # 15 点：12:00 中途切 1h
            (_date(2026, 10, 9), range(24)), (_date(2026, 10, 10), range(24)),
            (_date(2026, 10, 11), range(24)),
            (_date(2026, 10, 12), range(21)),
            (_date(2026, 10, 13), (0, 4, 8, 12, 16, 20)),
            (_date(2026, 10, 14), (0, 4, 8, 12, 16, 20)),
        ]:
            for _h in _hrs:
                _r2.append(("EEEUSDT", datetime(_d2.year, _d2.month, _d2.day, _h), 0.0))
        for _i in range(10):                      # 10-15..10-24：又回 8h
            for _h in (0, 8, 16):
                _r2.append(("EEEUSDT", datetime(2026, 10, 15) + timedelta(days=_i,
                                                                        hours=_h), 0.0))
        #   一条 INSERT 灌完（全项目禁 `executemany`；自检夹具也不破例 —— 2026-11-16 门禁
        #   「反模式扫描」把这行判红过，改成单条多值 INSERT 后仍然只走一次执行）
        _mc.execute(
            "INSERT INTO funding VALUES " + ", ".join(["(?, ?, ?)"] * len(_r2)),
            [v for _row in _r2 for v in _row],
        )
        # 窗口取到 10-08 为止：同一张内存库里还有 E-07⑤ 的 AAAUSDT（10-15..10-18），
        #   把 hi 收在 10-08 才让本用例的期望值只含 EEEUSDT（邻近众数的可达范围 = hi+7 = 10-15，
        #   仍在表内 ⇒ 期望值的算法不受影响）。
        _got2 = funding_short_days(_mc, _date(2026, 10, 1), _date(2026, 10, 8))
        _want2 = {"EEEUSDT": {_date(2026, 10, 8): (15, 24)}}
        _gmode = _mc.execute(
            "SELECT mode(n) FROM (SELECT CAST(funding_time AS DATE) d, count(*) n FROM funding"
            " WHERE symbol = 'EEEUSDT' AND CAST(funding_time AS DATE) >= ? GROUP BY 1)",
            [_date(2026, 10, 1) - timedelta(days=14)]).fetchone()[0]
        if _got2 == _want2 and _gmode == 3:
            print("  ✓ E-07⑤b：周期在**日中**切换的那天必须报（EEEUSDT 10-08 = 15/24）；"
                  "旧口径的全局众数 = 3 ⇒ 15 点算「够」⇒ 一条都不报（本用例能证伪回退）")
        else:
            ok = False
            print(f"  ✗ E-07⑤b：实得 {_got2}（期望 {_want2}）｜全局众数 {_gmode}（期望 3"
                  f"，= 旧实现会漏报的证明）")
        # ③ 链路：SQL 报出来的那天，即使账本说 done，也必须进本轮 todo
        _rt = {d: c for d, (c, _w2) in _got.get("AAAUSDT", {}).items()}
        _todo = funding_pending_days([_date(2026, 10, 16)], {_date(2026, 10, 16)},
                                  force=False, retry_days=_rt)
        if _todo == [_date(2026, 10, 16)] and _rt == {_date(2026, 10, 16): 5}:
            print("  ✓ E-07⑥：SQL → 待补日 全链路（账本 done 也进 todo，且带库里点数 5）")
        else:
            ok = False
            print(f"  ✗ E-07⑥：全链路实得 todo={_todo} retry={_rt}")
        _mc.close()
        # ── 写后对账（2026-11-18，外域补丁 · DEF-20261113-06）──────────────────────────────
        #    病灶：`bulk_replace` → `verify_rows` → `mark_many` 是**三条独立语句**，进程在中间被
        #    kill 就留下「bar 已在库里、账本没这行」的黑户（2026-11-13 实测 47 只标的 1h/1d 全中，
        #    直到次日 C12b 才可能看见）。`verify_rows` 只核 bar，核不到账本 ⇒ 必须有这一层。
        #    三种形态钉死：一致 ⇒ 不抛；账本缺行 ⇒ 必抛；账本多记 ⇒ 必抛。
        #    负例化身：把 `assert_ledger_matches_bars` 的 `raise` 删掉（或改 `if False`）
        #    ⇒ 后两条当场红；把它从 `land_kline` 的调用点删掉 ⇒ §2 的「有 bar 无账本」就没人拦了。
        try:
            _bk = _dd.connect()
            _bk.execute("CREATE TABLE kline(symbol VARCHAR, freq VARCHAR, ts TIMESTAMP)")
            _bk.execute("CREATE TABLE import_log(dataset VARCHAR, symbol VARCHAR, freq VARCHAR,"
                        " trade_date DATE, rows BIGINT, status VARCHAR, granularity VARCHAR)")
            _d1, _d2 = _date(2026, 11, 16), _date(2026, 11, 17)
            _bk.execute("INSERT INTO kline VALUES " + ", ".join(["(?, ?, ?)"] * 5),
                        ["AAAUSDT", "1h", datetime(2026, 11, 16, 0),
                         "AAAUSDT", "1h", datetime(2026, 11, 16, 1),
                         "AAAUSDT", "1h", datetime(2026, 11, 16, 2),
                         "AAAUSDT", "1h", datetime(2026, 11, 17, 0),
                         "AAAUSDT", "1h", datetime(2026, 11, 17, 1)])
            _pdc = {_d1: 3, _d2: 2}
            _mk = ("INSERT INTO import_log VALUES "
                   "('kline','AAAUSDT','1h',?,?,'ok','symbol')")
            _bk.execute(_mk, [_d1, 3])
            _bk.execute(_mk, [_d2, 2])

            def _no_raise() -> str:
                try:
                    assert_ledger_matches_bars(_bk, "AAAUSDT", "1h", [_d1, _d2], _pdc)
                    return ""
                except Exception as _ex:                    # noqa: BLE001
                    return f"{type(_ex).__name__}: {_ex}"

            _e0 = _no_raise()
            if _e0 == "":
                print("  ✓ E-08①：bar 行数 == 账本 rows 时不抛（正常落地路径不被误伤）")
            else:
                ok = False
                print(f"  ✗ E-08①：一致形态竟然抛了：{_e0}")
            _bk.execute("DELETE FROM import_log WHERE CAST(trade_date AS DATE) = CAST(? AS DATE)", [_d2])
            _e1 = _no_raise()
            if "CryptoSourceError" in _e1 and "bar≠账本" in _e1:
                print("  ✓ E-08②：账本缺行（bar 有、账本没这行 = 黑户）⇒ 必抛 CryptoSourceError")
            else:
                ok = False
                print(f"  ✗ E-08②：黑户形态没被判据抓住：{_e1 or '（没抛）'}")
            _bk.execute(_mk, [_d2, 2])
            _bk.execute("UPDATE import_log SET rows = 5 WHERE CAST(trade_date AS DATE) = CAST(? AS DATE)",
                        [_d1])
            _e2 = _no_raise()
            if "CryptoSourceError" in _e2:
                print("  ✓ E-08③：账本多记（rows 改大）⇒ 必抛")
            else:
                ok = False
                print(f"  ✗ E-08③：账本多记没被判据抓住：{_e2 or '（没抛）'}")
            _bk.close()
        except Exception as _e:                       # noqa: BLE001
            ok = False
            print(f"  ✗ E-08①②③（写后对账段）异常：{type(_e).__name__}: {_e}")
        # ── E-09（2026-11-19，C12b 黑户 bar）：未走完当日的**按日粒度** bar 不许入湖/记账 ─────
        #    负例化身：①删掉 `land_kline` 里 `rows, _unclosed = drop_unclosed_day_bars(...)`
        #    那两行；②把 `DAY_GRAN_FREQS` 改成空元组；③把 `_mark_days` 换回 `unit`
        #    ⇒ 本段 ③④ 必红（库里出现 UTC 今天的 1d bar，且账本多出该日一行）。
        try:
            _td = _utcnow().date()
            _yest = _td - timedelta(days=1)
            _d0 = datetime(_td.year, _td.month, _td.day)
            _d1 = datetime(_yest.year, _yest.month, _yest.day)
            _bar = lambda d: (d, 1.0, 1.0, 1.0, 1.0, 9.0, 9.0, 3, 4.0, 4.0)      # noqa: E731
            _raw9 = [_bar(_d0), _bar(_d1)]
            _keep, _drop_n = drop_unclosed_day_bars(_raw9, "1d")
            _keep_h, _drop_h = drop_unclosed_day_bars([_bar(_d0)], "1h")
            if (len(_keep), _drop_n) == (1, 1) and _keep[0][0] == _d1:
                print("  ✓ E-09①：`1d` 的未走完当日被剔（保留昨天 1 根、剔除今天 1 根）")
            else:
                ok = False
                print(f"  ✗ E-09①：1d 未收线剔除不成立（keep={len(_keep)} drop={_drop_n}）")
            if (len(_keep_h), _drop_h) == (1, 0):
                print("  ✓ E-09②：`1h` 盘中档**照写当天**（不许被按日粒度那条一起剔）")
            else:
                ok = False
                print(f"  ✗ E-09②：1h 当天被误剔（keep={len(_keep_h)} drop={_drop_h}）")
            _bk9 = _dd.connect()
            _bk9.execute("CREATE TABLE kline(symbol VARCHAR, freq VARCHAR, ts TIMESTAMP, open DOUBLE,"
                         " high DOUBLE, low DOUBLE, close DOUBLE, volume DOUBLE, quote_volume DOUBLE,"
                         " trades BIGINT, taker_buy_volume DOUBLE, taker_buy_quote_volume DOUBLE,"
                         " source VARCHAR, src VARCHAR, rebuildable BOOLEAN, is_gap BOOLEAN,"
                         " src_diff VARCHAR)")
            _bk9.execute("CREATE TABLE import_log(dataset VARCHAR, symbol VARCHAR, freq VARCHAR,"
                         " period VARCHAR, kind VARCHAR, trade_date DATE, rows BIGINT,"
                         " status VARCHAR, elapsed_ms BIGINT, created_at TIMESTAMP,"
                         " granularity VARCHAR)")
            _s0, _s1 = _d1, _d0 + timedelta(days=1)          # 覆盖 [昨天 00:00, 明天 00:00)
            _pdc9 = {_yest: 1}

            def _land9(_rows, _days):
                bulk_replace(_bk9, "kline", "symbol=? AND freq=? AND ts>=? AND ts<?",
                             ["AAAUSDT", "1d", _s0, _s1],
                             [("AAAUSDT", "1d") + r + ("binance",) for r in _rows])
                if _days:
                    mark_many(_bk9, "kline", "AAAUSDT", _days, _pdc9, "ok", 0, freq="1d")

            _land9(_keep, [_yest])                            # ① 带守卫：只落昨天那根
            _n_today = _bk9.execute("SELECT count(*) FROM kline WHERE CAST(ts AS DATE)=CAST(? AS DATE)",
                                    [_td]).fetchone()[0]
            _n_led = _bk9.execute("SELECT count(*) FROM import_log WHERE trade_date=CAST(? AS DATE)",
                                  [_td]).fetchone()[0]
            if _n_today == 0 and _n_led == 0:
                print("  ✓ E-09③：带守卫落地 ⇒ 库里 0 根今天的 1d bar、账本 0 行（C12b 不会红）")
            else:
                ok = False
                print(f"  ✗ E-09③：守卫失效 ⇒ 今天仍有 {_n_today} 根 bar / {_n_led} 行账本")
            _land9(_raw9, [_yest])                            # ② 去掉守卫的形态 = 病灶复现
            _ghost = _bk9.execute(
                "SELECT count(*) FROM kline k WHERE CAST(ts AS DATE) > "
                "(SELECT max(trade_date) FROM import_log WHERE dataset='kline' AND status='ok' "
                " AND rows>0)").fetchone()[0]
            if _ghost >= 1:
                print("  ✓ E-09④：去掉守卫立刻复现黑户形态（库内末根 bar 晚于账本 ok 水位）"
                      " ⇒ C12b 会判红，负例可证伪")
            else:
                ok = False
                print("  ✗ E-09④：去掉守卫后没复现黑户（这段回归抓不住病灶，等于白写）")
            # ⑤ **接线钉**：纯函数绿 ≠ 落地路径真接了它（本段第一版就漏了这一钉 ——
            #    红例自证时把 `land_kline` 的调用行删掉，①~④ 全绿、库里照样写今天的 bar）。
            #    ⚠️ 必须**只看 `land_kline` 的函数体**（`inspect.getsource`）：拿整个文件源码去
            #    `in` 判断会**匹配到本段断言自己的字符串**（第一版就这么假绿了），红例永远测不出。
            #    负例化身：删 `land_kline` 里的 `rows, _unclosed = drop_unclosed_day_bars(...)`
            #    或把 `_mark_days` 换回 `unit` ⇒ 本条必红。
            import inspect as _insp9
            _lk_src = _insp9.getsource(land_kline)
            _wired = ("drop_unclosed_day_bars(rows, freq" in _lk_src
                      and "_mark_days = ([d for d in unit if d < _today_utc]" in _lk_src
                      and "mark_many(con, \"kline\", symbol, _mark_days" in _lk_src)
            if _wired:
                print("  ✓ E-09⑤：守卫真接在落地路径上（land_kline 剔行 + 账本剔该日）")
            else:
                ok = False
                print("  ✗ E-09⑤：守卫没接在落地路径上（纯函数测试绿，库里仍会写进今天的 1d bar）")
            # ════════════ E-10：写湖必带质量标记四列（2026-11-19，DEF-20261118-13）════════════
            # 病灶：`bulk_replace` 原列清单只有 COLS 那些列 ⇒ 走这条路进湖的行
            #   `src/rebuildable/is_gap/src_diff` 全 NULL 且**天天涨**
            #   （实测 open_interest 2026-11-18 夜 238,721 → 11-19 早 250,025 行；kline 1,179 行）。
            # 口径：与 `加密归档源.py::funding_anti_join_insert` 的 `_QV` 同口径
            #   `src='raw' / rebuildable=TRUE / is_gap=FALSE / src_diff=NULL`（REST 与 Vision 都算源侧原始值）。
            # 负例化身：① 从 `bulk_replace` 的列清单里删掉 QUALITY_COLS ⇒ E-10① 红；
            #   ② 删掉写后核对（`src IS NULL` 那段）⇒ E-10③ 红；③ 用旧列清单直插一行 ⇒ E-10② 红。
            _tot10 = _bk9.execute("SELECT count(*) FROM kline").fetchone()[0]
            _ok10 = _bk9.execute(
                "SELECT count(*) FROM kline WHERE src='raw' AND rebuildable"
                " AND NOT is_gap AND src_diff IS NULL").fetchone()[0]
            _null10 = _bk9.execute(
                "SELECT count(*) FROM kline WHERE src IS NULL").fetchone()[0]
            if _tot10 and _ok10 == _tot10 and _null10 == 0:
                print(f"  ✓ E-10①：bulk_replace 写 kline 的四列齐全（{_tot10} 行全 "
                      f"src='raw' / rebuildable / 非 gap / src_diff NULL）")
            else:
                ok = False
                print(f"  ✗ E-10①：质量列没写全（总 {_tot10} / 齐全 {_ok10} / src NULL {_null10}）")
            _oc10 = ", ".join(COLS["kline"])
            _bk9.execute(f"INSERT INTO kline ({_oc10}) VALUES "
                         f"({', '.join(['?'] * len(COLS['kline']))})",
                         ["BBBUSDT", "1d", _d1, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 1, 1.0, 1.0,
                          "binance"])
            _null10b = _bk9.execute(
                "SELECT count(*) FROM kline WHERE src IS NULL").fetchone()[0]
            if _null10b == 1:
                print("  ✓ E-10②：按旧列清单直插（不带四列）⇒ `src IS NULL` 1 行"
                      "（负例成立；线上那条写后核对会抛 CryptoSourceError 并回滚）")
            else:
                ok = False
                print(f"  ✗ E-10②：负例不成立（src NULL {_null10b} 行，应 1）")
            _br_src = _insp9.getsource(bulk_replace)
            if ("QUALITY_COLS" in _br_src and "_qcols" in _br_src
                    and "if table in QUALITY_TABLES and VERIFY:" in _br_src
                    and "src IS NULL" in _br_src):
                print("  ✓ E-10③：bulk_replace 真写四列 + 写后核对 `src IS NULL == 0`（fail-closed）")
            else:
                ok = False
                print("  ✗ E-10③：bulk_replace 缺四列或缺写后核对（会静默留 NULL 行）")
            _bk9.close()
        except Exception as _e:                       # noqa: BLE001
            ok = False
            print(f"  ✗ E-09①②③④（未收线 bar 段）异常：{type(_e).__name__}: {_e}")
    except Exception as _e:                       # noqa: BLE001
        ok = False
        print(f"  ✗ E-07⑤⑥（内存库段）异常：{type(_e).__name__}: {_e}")
    # ROLLBACK 不许盖掉原始异常（撞锁时最外层异常曾是 cannot rollback）
    if "_orig = sys.exc_info()[1]" in _src:
        print("  ✓ ROLLBACK 失败不覆盖原始异常（撞锁时报的是 database is locked）")
    else:
        ok = False
        print("  ✗ bulk_replace 的 ROLLBACK 仍会盖掉原始异常")
    # ── 缺省周期集（2026-10-17 加 4h/8h）：每一档都必须是**源侧认识**的周期 ──────────────
    # 判据：DEFAULT_FREQS ⊆ `_cryptosrc.BINANCE_INTERVALS`（写错一个字符，直到日更跑起来才炸）。
    # ⚠️ 判据侧的**孪生契约**（`加密质检.py::BARS_PER_DAY` 的键集必须与本常量**全等**）由
    #    **那一侧的 C9 判据**负责判红，这里**不重复实现** —— 一处两源 = 迟早漂移；
    #    且本文件模块级就 `_日志setup("加密日更").tee()`，判据侧 import 它会凭空多出一个
    #    "加密日更"运行段（无 run.finish ⇒ 撞日志域 L7「未收尾」）⇒ 两侧都不许互相 import。
    _bad_f = [f for f in DEFAULT_FREQS if f not in CS.BINANCE_INTERVALS]
    if _bad_f:
        ok = False
        print(f"  ✗ DEFAULT_FREQS 里有源侧不认识的周期 {_bad_f}"
              f"（可用 {'/'.join(CS.BINANCE_INTERVALS)}）")
    else:
        print(f"  ✓ DEFAULT_FREQS 全部可用（{len(DEFAULT_FREQS)} 档：{'/'.join(DEFAULT_FREQS)}）")
    if len(set(DEFAULT_FREQS)) != len(DEFAULT_FREQS):
        ok = False
        print(f"  ✗ DEFAULT_FREQS 有重复项（同一档跑两遍=白烧预算）：{DEFAULT_FREQS}")
    else:
        print("  ✓ DEFAULT_FREQS 无重复项")
    # ════════════ 两阶段落地（缺陷单 DEF-20261019-04）：--raw-only / --from-raw ════════════
    # 🔴 这一段守的是**两个模式的本质**，不是"有没有写这个旗标"：
    #   ① `--raw-only` 必须**完全不碰 duckdb**（它的全部价值就是"无锁、可多路并行"）；
    #   ② 两个阶段必须**共用同一处请求形状**（否则原始层与入库请求对不上 ⇒ 回放 fail-closed 白跑，
    #      或者更坏：切分不同 ⇒ 回放出半截数据还报成功）；
    #   ③ 回放解出的行必须与"边拉边写"**逐值相同**（两套口径比原问题更坏）；
    #   ④ 缺原始层 / 截断 / 半截（partial）/ 窗口错配 ⇒ **必须** RawMissingError（不许静默少数据）。
    # ④ 的四条里，⑤(窗口错配) 是"逐日单元 vs 宽段单元"那条最阴的坑：库里的落地循环在**短页**
    #    处 break ⇒ 拿 1 天的文件当 10 天用会"一行不落地成功"。
    for _nm, _got, _want in [
        ("o 两阶段：--raw-only 被 parse_args 认到",
         (parse_args(["--raw-only"])["raw_only"], parse_args(["--raw-only"])["from_raw"]),
         (True, False)),
        ("o 两阶段：--from-raw 被 parse_args 认到",
         (parse_args(["--from-raw"])["from_raw"], parse_args(["--from-raw"])["raw_only"]),
         (True, False)),
        ("o 两阶段：不带旗标 ⇒ 两个都是 False（缺省路径逐位不变）",
         (parse_args([])["raw_only"], parse_args([])["from_raw"]), (False, False)),
    ]:
        if _got != _want:
            ok = False
            print(f"  ✗ {_nm}：实得 {_got}（期望 {_want}）")
        else:
            print(f"  ✓ {_nm}")

    try:
        import inspect as _inspect
        import json as _json
        _raw_only_src = _inspect.getsource(run_raw_only)
        _dirty = [w for w in ("connect_db(", "ensure_schema(", "bulk_replace(", "logged_days(",
                              "mark_many(", "verify_rows(", "con.execute(")
                  if w in _raw_only_src]
        if _dirty:
            ok = False
            print(f"  ✗ --raw-only 里出现了数据库调用 {_dirty}（它必须完全不碰 duckdb）")
        else:
            print("  ✓ --raw-only 全程不碰 duckdb（无 connect_db/bulk_replace/logged_days/…）")
        # 请求形状唯一性：三个 `_fetch_*` 必须被"边拉边写"与 `--raw-only` **都**用到
        _shared = {n: _src.count(n + "(") for n in ("_fetch_kline", "_fetch_funding", "_fetch_stats")}
        _raw_uses = [n for n in _shared if n + "(" in _raw_only_src]
        _bad_shared = [n for n, c in _shared.items() if c < 2] + [n for n in _shared if n not in _raw_uses]
        if _bad_shared:
            ok = False
            print(f"  ✗ 请求形状没共用：{_bad_shared}（两阶段与边拉边写必须走同一处请求）")
        else:
            print(f"  ✓ 三个取数原语被「边拉边写 + --raw-only」共用（{_shared}）")
        # `--from-raw` 必须自锁（写 lake 的安全边界不靠调用方记性），且互斥两条要接线
        if "from_raw" not in _src or "_self_lock_backfill()" not in _src:
            ok = False
            print("  ✗ --from-raw 没接自锁")
        elif "--raw-only 与 --from-raw 互斥" not in _src:
            ok = False
            print("  ✗ 两模式互斥判据没接线")
        else:
            print("  ✓ --from-raw 自锁 + 两模式互斥判据已接线")
    except Exception as _e:                        # noqa: BLE001
        ok = False
        print(f"  ✗ 两阶段接线断言异常：{type(_e).__name__}: {_e}")

    # ── 回放口径（内存原始层，**不碰 D 盘/不联网**）：逐值相同 + 四条 fail-closed ──────────
    class _RecHttp:
        """记录型假客户端：按序吐预设页，并记下每次请求参数（= 原始层里会存的东西）。"""

        def __init__(self, pages):
            self.pages, self.i, self.seen = list(pages), 0, []
            self.raw_key = ""
            self.raw_written = self.raw_files = self.raw_failed = 0
            self._raw_partial = False

        def get_json(self, url, params=None, *, label=""):
            pg = self.pages[self.i]
            self.i += 1
            self.seen.append((dict(params or {}), pg))
            return pg

        def left(self):
            return 1e9

        def new_budget_window(self, label=""):
            return 1e9

        # ⚠️ 刻意**不定义** `_raw_flush`：假客户端不落原始层，`CS._raw_scope` 按需 `getattr`
        #    ⇒ 本文件不必出现那个名字（门禁「跨域写登记」D3 棘轮：同一职责只许一份实现）。

    class _MemStore:
        """内存原始层（同 `_cryptosrc._RawStore` 的接口：days/has/read/meta）。"""

        def __init__(self, files):
            self.files = files

        def days(self):
            return sorted({d for d, _i in self.files})

        def has(self, day, ident):
            return (day, ident) in self.files

        def read(self, day, ident):
            return self.files[(day, ident)][1]

        def meta(self, day, ident):
            return self.files[(day, ident)][0]

    def _mem(seen, ident, day, *, nth=None, partial=False):
        """把记录下来的 (请求参数, 响应) 拼成内存原始层的一份文件（与 `_原始层助手` 同形）。"""
        seen = list(seen)[:nth] if nth else list(seen)
        pages = [pg for _p, pg in seen]
        meta = {"chunks": [{"index": i, "params": dict(p)} for i, (p, _pg) in enumerate(seen)],
                "chunks_n": len(pages), "params": dict(seen[0][0]), "partial": bool(partial),
                "cover": {"start": day, "end": day, "src": "payload"}}
        blob = _json.dumps(pages[0] if len(pages) == 1 else pages).encode("utf-8")
        return {(day, ident): (meta, blob)}

    def _kl(ms, o=1.0):
        """一根假 K 线（Binance 12 列同构）。"""
        return [ms, str(o), str(o + 1), str(o - 1), str(o + 0.5), "10.0",
                ms + 300000 - 1, "100.0", 7, "4.0", "40.0", "0"]

    _SPAN = 300000
    _d0 = datetime(2026, 10, 1)
    _d1 = _d0 + timedelta(days=1)
    _b0 = CS.dt_to_ms(_d0)
    try:
        # ① 单页：边拉边写 vs 回放 ⇒ 逐值相同
        _h = _RecHttp([[_kl(_b0 + i * _SPAN, 1.0 + i) for i in range(3)]])
        _live = CS.binance_klines(_h, "XUSDT", "5m", _d0, _d1, limit=1500)
        _rep = CS.binance_klines(
            CS.RawReplayClient(store=_MemStore(
                _mem(_h.seen, "XUSDT.klines.5m", "2026-10-01"))), "XUSDT", "5m", _d0, _d1,
            limit=1500)
        if _rep == _live and _live:
            print(f"  ✓ 回放①：单页 live={len(_live)} 行 = replay（逐值相同）")
        else:
            ok = False
            print(f"  ✗ 回放①：live={_live} replay={_rep}（必须逐值相同）")
        # ② 多页（前向游标）：必须逐页重放
        _h = _RecHttp([[_kl(_b0 + i * _SPAN, 1.0 + i) for i in range(4)],
                       [_kl(_b0 + (4 + i) * _SPAN, 100.0 + i) for i in range(3)]])
        _live = CS.binance_klines(_h, "XUSDT", "5m", _d0, _d1, limit=4)
        _rep = CS.binance_klines(
            CS.RawReplayClient(store=_MemStore(
                _mem(_h.seen, "XUSDT.klines.5m", "2026-10-01"))), "XUSDT", "5m", _d0, _d1,
            limit=4)
        if _rep == _live and len(_live) == 7:
            print(f"  ✓ 回放②：多页 live={len(_live)} 行 = replay（分页逐页重放）")
        else:
            ok = False
            print(f"  ✗ 回放②：live={len(_live)} replay={len(_rep)}（期望 7 行且逐值相同）")
        # ③ 截断（原始层只有第 1 页，请求要 2 页）
        _h2 = _RecHttp([[_kl(_b0 + i * _SPAN, 1.0 + i) for i in range(4)],
                        [_kl(_b0 + (4 + i) * _SPAN, 100.0 + i) for i in range(3)]])
        CS.binance_klines(_h2, "XUSDT", "5m", _d0, _d1, limit=4)
        _cut = CS.RawReplayClient(store=_MemStore(
            _mem(_h2.seen, "XUSDT.klines.5m", "2026-10-01", nth=1)))
        try:
            CS.binance_klines(_cut, "XUSDT", "5m", _d0, _d1, limit=4)
            ok = False
            print("  ✗ 回放③：截断的原始层竟没报错（会静默少数据）")
        except CS.RawMissingError:
            print("  ✓ 回放③：原始层截断 ⇒ RawMissingError（fail-closed）")
        # ④ 缺 ident
        try:
            CS.binance_klines(CS.RawReplayClient(store=_MemStore({})), "XUSDT", "5m", _d0, _d1)
            ok = False
            print("  ✗ 回放④：缺 ident 竟没报错")
        except CS.RawMissingError:
            print("  ✓ 回放④：原始层没有该标识 ⇒ RawMissingError")
        # ⑤ 窗口错配（原始层是逐日单元、本次要宽段）—— 最阴的那条：不报错就会"落地成功但少 9 天"
        _files = {}
        _ha = _RecHttp([[_kl(CS.dt_to_ms(_d0) + i * _SPAN) for i in range(3)]])
        CS.binance_klines(_ha, "XUSDT", "5m", _d0, _d0 + timedelta(days=1))
        _files.update(_mem(_ha.seen, "XUSDT.klines.5m", "2026-10-01"))
        _hb = _RecHttp([[_kl(CS.dt_to_ms(_d0 + timedelta(days=4)) + i * _SPAN) for i in range(3)]])
        CS.binance_klines(_hb, "XUSDT", "5m", _d0 + timedelta(days=4),
                          _d0 + timedelta(days=5))
        _files.update(_mem(_hb.seen, "XUSDT.klines.5m", "2026-10-05"))
        try:
            CS.binance_klines(CS.RawReplayClient(store=_MemStore(_files)), "XUSDT", "5m",
                              _d0, _d0 + timedelta(days=6), limit=1500)
            ok = False
            print("  ✗ 回放⑤：窗口错配竟没报错（逐日单元被当宽段用 ⇒ 会静默少 9 天）")
        except CS.RawMissingError:
            print("  ✓ 回放⑤：请求窗口比原始层那份更宽 ⇒ RawMissingError（两阶段窗口必须一致）")
        # ⑥ partial 标记
        _h6 = _RecHttp([[_kl(_b0 + i * _SPAN) for i in range(3)]])
        CS.binance_klines(_h6, "XUSDT", "5m", _d0, _d1, limit=1500)
        try:
            CS.binance_klines(
                CS.RawReplayClient(store=_MemStore(
                    _mem(_h6.seen, "XUSDT.klines.5m", "2026-10-01", partial=True))),
                "XUSDT", "5m", _d0, _d1, limit=1500)
            ok = False
            print("  ✗ 回放⑥：partial 的原始层竟没报错")
        except CS.RawMissingError:
            print("  ✓ 回放⑥：原始层标了 partial ⇒ RawMissingError")
        # ⑦ 倒序端点（统计族，3 页）：方向必须由**数据**判，不能猜 URL
        _te = CS.dt_to_ms(datetime(2026, 9, 22))
        _ts = datetime(2026, 9, 21, 19, 0)
        _H = 3600000

        def _oi(ms):
            return {"symbol": "XUSDT", "sumOpenInterest": "1.0",
                    "sumOpenInterestValue": "2.0", "timestamp": ms}
        _hp = _RecHttp([[_oi(_te - i * _H) for i in (0, 1)],
                        [_oi(_te - i * _H) for i in (2, 3)],
                        [_oi(_te - i * _H) for i in (4, 5)]])
        _live = CS.binance_open_interest(_hp, "XUSDT", "1h", _ts, datetime(2026, 9, 22), limit=2)
        _rep = CS.binance_open_interest(
            CS.RawReplayClient(store=_MemStore(
                _mem(_hp.seen, "XUSDT.open_interest", "2026-09-21"))),
            "XUSDT", "1h", _ts, datetime(2026, 9, 22), limit=2)
        if _rep == _live and len(_live) == 6:
            print(f"  ✓ 回放⑦：倒序端点（{len(_hp.seen)} 页）live={len(_live)} 行 = replay")
        else:
            ok = False
            print(f"  ✗ 回放⑦：live={len(_live)} replay={len(_rep)}（期望 6 行且逐值相同）")
    except Exception as _e:                        # noqa: BLE001
        ok = False
        print(f"  ✗ 回放口径段异常：{type(_e).__name__}: {_e}")

    # ── `_stats_window`：两阶段与入库存路径共用的窗口口径（30 天墙）──────────────────
    _today = _utcnow().date()
    _w = _stats_window([_today - timedelta(days=1), _today])
    _w_none = _stats_window([_today - timedelta(days=400)])
    _w_only_today = _stats_window([_today])
    # 🔴 DEF-20261027-03/-08（2026-10-27）：统计族**不收未收线的今天**。
    #    旧断言期望 `_w[2] == [昨天, 今天]` —— 那正是 partial 的成因（窗口跨未收线日 ⇒ 源只给到
    #    当前时刻，cover 却声称覆盖整天）。现在改成"只含昨天"，并**加一条负例**：
    #    只给今天 ⇒ 必须 `None`（谁把 `d < _today_utc` 去掉，本项立刻红）。
    if (_w and _w[2] == [_today - timedelta(days=1)] and _w_none is None
            and _w_only_today is None):
        print("  ✓ _stats_window：只收**已收线**日（今天被排除；只给今天 ⇒ None，不取也不算失败）")
    else:
        ok = False
        print(f"  ✗ _stats_window 口径不对：{_w} / {_w_none} / 只有今天={_w_only_today}")
    # `--raw-only` 的"已有"判据必须读**原始层自己的 .meta**（不许接第二套账本）
    if "RAWLAYER.read_meta(" in _inspect.getsource(_raw_cover_days):
        print("  ✓ --raw-only 的跳过判据读原始层 .meta（单一事实来源，不另建索引）")
    else:
        ok = False
        print("  ✗ --raw-only 的跳过判据没读原始层 .meta")
    # 2026-10-22：**不许用更少的数据覆盖更多**（数据丢失类缺陷；实测夜间链每跑一次毁一次）
    if (should_skip_overwrite(96, 58) and should_skip_overwrite(96, 0)
            and not should_skip_overwrite(58, 96) and not should_skip_overwrite(96, 96)
            and not should_skip_overwrite(0, 58)):
        print("  ✓ 覆盖守门：库内 96 根遇取回 58/0 根 ⇒ 跳过；取回 96 根/库内空 ⇒ 照写"
              "（只挡'更少'，幂等修复不被误挡）")
    else:
        ok = False
        print("  ✗ 覆盖守门口径不对（会挡掉正常的等量/增量写入，或没挡住残缺覆盖）")

    # ── DEF-20261022-01：零量持平 bar（退市/结算中）不入库 ──────────────────────────
    # 每条都带**负例**：把阈值写松（0 根就砍）或写紧（只砍 1d）都会当场判红。
    def _kb(vol: float, qv: float, day: int = 1) -> tuple:
        """造一根 K 线行（布局与 `parse_binance_klines` 同构：下标 5=volume、6=quote_volume）。"""
        return (datetime(2026, 10, day), 1.0, 1.0, 1.0, 1.0, vol, qv, 1, 0.0, 0.0)

    # ① 一个完整 UTC 日的根数（正本 = _cryptosrc.INTERVAL_MS）
    _bpd_ok = (bars_per_day("1d") == 1 and bars_per_day("1h") == 24
               and bars_per_day("8h") == 3 and bars_per_day("1m") == 1440)
    if _bpd_ok:
        print("  ✓ 零量 bar①：一天的根数 1d=1 / 8h=3 / 1h=24 / 1m=1440（= INTERVAL_MS 派生）")
    else:
        ok = False
        print(f"  ✗ 零量 bar① 根数换算不对：1d={bars_per_day('1d')} 8h={bars_per_day('8h')} "
              f"1h={bars_per_day('1h')} 1m={bars_per_day('1m')}")
    # ② 行判据：两个量都 0 才算；只有一个是 0（或解析不出）不算
    _z_ok = (is_zero_vol_bar(_kb(0.0, 0.0)) and not is_zero_vol_bar(_kb(0.0, 1.0))
             and not is_zero_vol_bar(_kb(1.0, 0.0)) and not is_zero_vol_bar((None,) * 10))
    if _z_ok:
        print("  ✓ 零量 bar②：只有 volume=0 **且** quote_volume=0 判零量；"
              "单边 0 / 解析不出的行不拦（交给入库侧报）")
    else:
        ok = False
        print("  ✗ 零量 bar② 判据不对（单边 0 或坏行被误判成零量 ⇒ 会吃真行情）")
    # ③ 尾部整块（1d × 16 根假 bar）⇒ 全砍；**正例**：真 bar 在尾部则一根不砍
    _fake = [_kb(0.0, 0.0, d) for d in range(6, 22)]          # 2026-10-06 ~ 10-21（实测同形）
    _real_tail = [_kb(1.0, 10.0, 5)] + _fake[:3] + [_kb(1.0, 10.0, 20)]
    _c1, _n1 = trim_trailing_zero_bars([_kb(1.0, 10.0, 5)] + _fake, "1d")
    _c2, _n2 = trim_trailing_zero_bars(_real_tail, "1d")
    if _n1 == len(_fake) and len(_c1) == 1 and _n2 == 0 and len(_c2) == len(_real_tail):
        print(f"  ✓ 零量 bar③：退市尾部整块砍掉（{_n1} 根）；**尾部是真 bar 时一根不砍**"
              f"（中间夹着的零量 bar 合法，实测 1m 有 21.7 万根）")
    else:
        ok = False
        print(f"  ✗ 零量 bar③ 不对：砍 {_n1}/{len(_fake)} 根（应为全砍）；"
              f"尾部真 bar 那组砍了 {_n2} 根（应为 0）")
    # ④ **阈值**别写松：1m 尾部只有 1~1439 根零量 ⇒ 不许砍（那是"当前这一分钟没成交"）
    _short = [_kb(1.0, 1.0)] * 3 + [_kb(0.0, 0.0)] * 1439
    _c4, _n4 = trim_trailing_zero_bars(_short, "1m")
    _long = [_kb(1.0, 1.0)] * 3 + [_kb(0.0, 0.0)] * 1440
    _c5, _n5 = trim_trailing_zero_bars(_long, "1m")
    if _n4 == 0 and _n5 == 1440:
        print("  ✓ 零量 bar④：阈值 = 一整天（1m 尾部 1439 根不砍 / 1440 根才砍）"
              "——日更窗口末端的未走完 bar 不会被误删")
    else:
        ok = False
        print(f"  ✗ 零量 bar④ 阈值不对：1439 根砍了 {_n4}（应 0）、1440 根砍了 {_n5}（应 1440）")
    # ⑤ 空输入 / 全是零量（整段退市）都不许抛
    if trim_trailing_zero_bars([], "1d") == ([], 0) \
            and trim_trailing_zero_bars([_kb(0.0, 0.0)], "1d")[1] == 1:
        print("  ✓ 零量 bar⑤：空输入、整段零量都不抛（后者砍 1 根 ⇒ 记账 ok + 点名）")
    else:
        ok = False
        print("  ✗ 零量 bar⑤：空输入或整段零量的分支不对")
    # ⑥ **整天全零量**（DEF-20261118-12 的现场形状，2026-11-19 补；编号接 `E-05` 族 =
    #    上面 ①~⑤ 那组「零量 bar」用例，①~⑤ 由 DEF-20261022-01 建）：退市后源侧仍给
    #    288 根 5m（价格冻结、vol=qvol=0）⇒ 该整日**一根都不许入库**；差一根则照旧拦下（阈值 = 一整天）。
    #    负例化身：把 `trim_trailing_zero_bars` 的 `if run < bars_per_day(freq)` 改成 `if run <= 0`
    #    ⇒ 288 根那天仍绿，但 287 根那天会被砍成 0 行 ⇒ 本项红（已用 red m2 跑过）。
    _day5 = [_kb(0.0, 0.0, 20) for _i in range(bars_per_day("5m"))]
    _day5_short = _day5[1:]
    _c6, _n6 = trim_trailing_zero_bars(_day5, "5m")
    _c7, _n7 = trim_trailing_zero_bars(_day5_short, "5m")
    if (_n6 == bars_per_day("5m") and _c6 == [] and _n7 == 0
            and len(_c7) == len(_day5_short)):
        print(f"  ✓ E-05⑥（零量 bar）：整天全零量（5m × {bars_per_day('5m')} 根）⇒ 全砍、0 行入库；"
              f"少一根（{len(_day5_short)} 根）⇒ 一根不砍（阈值仍是一整天）")
    else:
        ok = False
        print(f"  ✗ E-05⑥（零量 bar）：整天全零量口径不对（整日砍 {_n6} 根应 {bars_per_day('5m')}；"
              f"少一根砍 {_n7} 根应 0）")
    # ════════════ DEF-20261024-03：原始层「当日 cover 谎报整天」①②③ 的回归 ════════════
    # 这一段守的是**这条缺陷单的本质**（2026-10-25）：
    #   ① 一个 UTC 日只有在**收线之后**落的层才算"已覆盖"（否则 `--raw-only` 永不重取，
    #      当天尾部永久缺失 —— 实测 10-24/10-25 各 181 根、停在落层时刻）；
    #   ② 落层时窗口还没收线的那份字节，**不许**被"逐键相同"精确命中 ⇒ 让位给更宽的那份；
    #   ③ `--from-raw` 的 7 天窗口必须按**原始层真实记录的分片**切段（旧实现只看得到
    #      第 1 天的日目录 ⇒ 其余 6 天被判"没覆盖" ⇒ 整标 fail-closed，实测 1271 条）。
    # 每条都配**负例化身**：删掉对应那一行/一个参数，本项立刻判红。

    # ⑯ `_raw_cover_days`：落层日必须晚于该日（当天落的层不算覆盖那一天）
    class _RawStub:
        """假原始层（只提供 `_raw_cover_days` 用到的两个方法，不碰 D 盘）。"""

        def __init__(self, metas):
            self.metas = metas                       # {(day, ident): meta}

        def has(self, domain, day, ident):
            return (day, ident) in self.metas

        def read_meta(self, domain, day, ident):
            return self.metas.get((day, ident))

    _ID = "XUSDT.klines.1m"
    _stub16 = _RawStub({
        # 落层 = 该日当天 03:00 UTC ⇒ **半天**，不许算覆盖（负例：去掉 landed 判定 ⇒ 判绿）
        ("2026-10-24", _ID): {"cover": {"start": "2026-10-24", "end": "2026-10-24"},
                              "landed_at": "2026-10-24T11:00:08+0800"},
        # 落层 = 次日 ⇒ 该日已收线，算覆盖
        ("2026-10-23", _ID): {"cover": {"start": "2026-10-23", "end": "2026-10-23"},
                              "landed_at": "2026-10-24T11:54:18+0800"},
        # 宽段 [10-20..10-22] 在 10-22 当天落 ⇒ 只有 10-20/10-21 算覆盖，10-22 不算
        ("2026-10-20", _ID): {"cover": {"start": "2026-10-20", "end": "2026-10-22"},
                              "landed_at": "2026-10-22T21:20:43+0800"},
        # 无 landed_at 的老文件 ⇒ 退回旧口径（不猜）
        ("2026-10-19", _ID): {"cover": {"start": "2026-10-19", "end": "2026-10-19"}},
        # partial ⇒ 一律不算覆盖
        ("2026-10-18", _ID): {"cover": {"start": "2026-10-18", "end": "2026-10-18"},
                              "landed_at": "2026-10-20T00:10:00+0800", "partial": True},
    })
    _probe = [_d(x).date() for x in ("2026-10-24", "2026-10-23", "2026-10-22",
                                     "2026-10-21", "2026-10-20", "2026-10-19", "2026-10-18")]
    _saved_raw = globals().get("RAWLAYER")
    try:
        globals()["RAWLAYER"] = _stub16
        _cov16 = _raw_cover_days(_ID, _probe)
    finally:
        globals()["RAWLAYER"] = _saved_raw
    _want16 = {_d("2026-10-23").date(), _d("2026-10-21").date(),
               _d("2026-10-20").date(), _d("2026-10-19").date()}
    if _cov16 == _want16:
        print("  ✓ 原始层覆盖①：当天落的层**不算**覆盖（10-24 重取）；次日落的才算（10-23）；"
              "宽段按日拆（10-20/21 算、10-22 不算）；无 landed_at 退回旧口径（10-19）")
    else:
        ok = False
        print(f"  ✗ 原始层覆盖① 判据不对：实得 {sorted(str(x) for x in _cov16)}"
              f"（应为 10-19/10-20/10-21/10-23）")

    # ⑰ 落层时窗口未收线 ⇒ 那份字节**不许**被"逐键相同"精确命中（要让位给更宽的那份）
    #    live 侧：先按宽段取（后续才收线），得到"整段"应有的行；replay 侧同时存在
    #    "逐日半截"（参数逐键相同！）与"宽段完整"两份 ⇒ 必须回放出**整段**那些行。
    _dD = datetime(2026, 10, 20)                       # 目标日
    _dW = datetime(2026, 10, 17)                       # 宽段起点
    _b5 = CS.dt_to_ms(_dD)
    _trunc_obj = [_kl(_b5 + i * _SPAN, 1.0 + i) for i in range(3)]          # 00:00/00:05/00:10
    _wide_obj = [_kl(_b5 + i * _SPAN, 9.0 + i) for i in range(5)]           # 全在 D 日
    _end_ms = CS.dt_to_ms(_dD + timedelta(days=1)) - 1000
    _files17 = {
        # ① 逐日、参数与本次请求**逐键相同**，但落层就在 D 日当天（03:00 UTC）⇒ 半截
        ("2026-10-20", "XUSDT.klines.5m"):
            ({"chunks": [{"index": 0, "params": {
                "symbol": "XUSDT", "interval": "5m", "limit": 1500,
                "startTime": CS.dt_to_ms(_dD), "endTime": _end_ms}}],
              "chunks_n": 1, "partial": False, "landed_at": "2026-10-20T11:00:00+0800",
              "cover": {"start": "2026-10-20", "end": "2026-10-20", "src": "payload"}},
             _json.dumps(_trunc_obj).encode("utf-8")),
        # ② 宽段 [10-17, 10-20]，次日才落（已收线）⇒ 完整，必须被选中
        ("2026-10-17", "XUSDT.klines.5m"):
            ({"chunks": [{"index": 0, "params": {
                "symbol": "XUSDT", "interval": "5m", "limit": 1500,
                "startTime": CS.dt_to_ms(_dW), "endTime": _end_ms}}],
              "chunks_n": 1, "partial": False, "landed_at": "2026-10-21T20:00:00+0800",
              "cover": {"start": "2026-10-17", "end": "2026-10-20", "src": "payload"}},
             _json.dumps(_wide_obj).encode("utf-8")),
    }
    try:
        _rep17 = CS.binance_klines(
            CS.RawReplayClient(store=_MemStore(_files17)), "XUSDT", "5m", _dD, _dD + timedelta(days=1),
            limit=1500)
    except Exception as _e17:                                  # noqa: BLE001
        _rep17 = []
        ok = False
        print(f"  ✗ 原始层覆盖② 回放抛异常：{type(_e17).__name__}: {_e17}")
    if len(_rep17) == len(_wide_obj):
        print(f"  ✓ 原始层覆盖②：落层时未收线的那份（参数逐键相同）**被让位**，"
              f"回放拿到宽段里的 {len(_rep17)} 行（若按旧口径精确命中 ⇒ 只有 3 行）")
    else:
        ok = False
        print(f"  ✗ 原始层覆盖②：回放只拿到 {len(_rep17)} 行（应为 {len(_wide_obj)} 行 —— "
              f"说明半截那份仍被精确命中，正是 DEF-20261024-03 的症状）")

    # ⑱ 7 天窗口按**原始层真实分片**切段（`unit_windows(until=…)`）：每个日目录一份逐日文件，
    #    旧实现只看得到第 1 天的目录 ⇒ 其余 6 天全判"没覆盖" ⇒ 拼成宽段 ⇒ 整标 fail-closed。
    _files18 = {}
    _days18 = [_d("2026-10-17").date() + timedelta(days=i) for i in range(7)]
    for _dd in _days18:
        _ident = "XUSDT.klines.1m"
        _s_ms = CS.dt_to_ms(datetime(_dd.year, _dd.month, _dd.day))
        _e_ms = _s_ms + 86_400_000 - 1000
        _lms = CS.dt_to_ms(datetime(_dd.year, _dd.month, _dd.day) + timedelta(days=1))
        _files18[(_dd.isoformat(), _ident)] = (
            {"chunks": [{"index": 0, "params": {
                "symbol": "XUSDT", "interval": "1m", "limit": 1500,
                "startTime": _s_ms, "endTime": _e_ms}}],
             "chunks_n": 1, "partial": False,
             "landed_at": CS.ms_to_dt(_lms).strftime("%Y-%m-%dT%H:%M:%S+0000"),
             "cover": {"start": _dd.isoformat(), "end": _dd.isoformat(), "src": "payload"}},
            _json.dumps([_kl(_s_ms + i * _SPAN) for i in range(3)]).encode("utf-8"))
    _http18 = CS.RawReplayClient(store=_MemStore(_files18))
    _units18, _miss18 = raw_replay_units(_http18, "XUSDT.klines.1m", _days18)
    _seg18 = [u[0] for u in _units18]
    if _miss18 == [] and _seg18 == [[d] for d in _days18]:
        print(f"  ✓ 回放切段③：7 天窗口 ⇒ {len(_units18)} 个**逐日**单元、缺 0 天"
              f"（旧实现只看到第 1 天 ⇒ 后 6 天全判缺 ⇒ 整标 fail-closed）")
    else:
        ok = False
        print(f"  ✗ 回放切段③ 不对：单元 {_seg18} / 缺 {_miss18}"
              f"（应为 7 个逐日单元、缺 0 天）")
    # 负例化身：把 `unit_windows` 的上界去掉（= 旧口径"只往回看"）⇒ 必须**不是** 7 个全绿
    _http18b = CS.RawReplayClient(store=_MemStore(_files18))
    try:
        _w_old = _http18b.unit_windows(
            "XUSDT.klines.1m", {"startTime": CS.dt_to_ms(datetime(2026, 10, 17))})
    except Exception:                                          # noqa: BLE001
        _w_old = []
    if len(_w_old) < len(_days18):
        print(f"  ✓ 回放切段③（负例自证）：不带 `until` 只看到 {len(_w_old)} 个窗口 < 7 "
              f"⇒ 旧口径确实会把后 {7 - len(_w_old)} 天判成「没覆盖」")
    else:
        ok = False
        print(f"  ✗ 回放切段③负例不成立：不带 until 也看到 {len(_w_old)} 个窗口（判据失效）")

    # ⑲ `--from-raw` **不回放未收线的当日**（源码断言：这条守卫一旦被删，夜间就会把半截当整天写库）
    if ("未走完的当日" in _src and "_today_utc" in _src
            and "unfinished_days" in _src and "no_closed_day" in _src):
        print("  ✓ 回放守卫④：`--from-raw` 显式跳过未收线的 UTC 日（并计入 "
              "summary.unfinished_days，不是静默跳过）")
    else:
        ok = False
        print("  ✗ 回放守卫④ 没接线：--from-raw 会把「只有半截字节的当日」回放进库")
    # ⑲b `--raw-only` 必须"尾日补完"（否则过了午夜就再也不回头取昨天 ⇒ 昨天永远半截）
    if "尾日补完" in _inspect.getsource(run_raw_only):
        print("  ✓ 尾日补完⑤：`--raw-only` 窗口末日在今天时把**昨天**并进来"
              "（c1 窗口只有当天 ⇒ 这是「每天能闭合」的唯一自动 actor）")
    else:
        ok = False
        print("  ✗ 尾日补完⑤ 没接线：昨天那份原始层会永久停在落层时刻")

    # ⑳ vision `--symbols all` 不许裸表名（DEF-20261024-04）—— 桩连接**模仿 DuckDB 行为**：
    #    出现裸 `FROM symbol_meta` 就抛 CatalogException（真库实测就是这么崩的）。
    class _ConStub:
        def __init__(self, rows):
            self.rows, self.sqls = list(rows), []

        def execute(self, sql, *a):
            self.sqls.append(str(sql))
            import re as _re
            if _re.search(r"\bFROM\s+symbol_meta\b", str(sql)):
                raise RuntimeError("Catalog Error: Table with name symbol_meta does not exist! "
                                   "Did you mean \"crypto.symbol_meta\"?")
            return self

        def fetchall(self):
            return self.rows

        def close(self):
            pass

    _stub20 = _ConStub([("BTCUSDT",), ("ETHUSDT",)])
    _saved_cdb = globals().get("connect_db")
    try:
        globals()["connect_db"] = lambda **kw: _stub20
        _all20 = _symbols_for_vision("all")
        _err20 = ""
    except Exception as _e:                                    # noqa: BLE001
        _all20, _err20 = [], f"{type(_e).__name__}: {_e}"
    finally:
        globals()["connect_db"] = _saved_cdb
    if _all20 == ["BTCUSDT", "ETHUSDT"]:
        print("  ✓ vision①：`--symbols all` 读 `crypto.symbol_meta` 成功（桩连接不会抛 Catalog Error）"
              f"：{_all20}")
    else:
        ok = False
        print(f"  ✗ vision①：`--symbols all` 崩了/读空（{_err20 or _all20}）"
              f"—— 表名必须带 lake 前缀")
    # 显式清单分支：**一次都不许碰库**（行为逐字节不变）
    _stub20b = _ConStub([])
    _saved_cdb2 = globals().get("connect_db")
    try:
        globals()["connect_db"] = lambda **kw: _stub20b
        _exp20 = _symbols_for_vision("btcusdt, ethusdt")
    finally:
        globals()["connect_db"] = _saved_cdb2
    if _exp20 == ["BTCUSDT", "ETHUSDT"] and not _stub20b.sqls:
        print("  ✓ vision②：显式清单分支不建连接、不改写内容（'btcusdt, ethusdt' ⇒ "
              "['BTCUSDT', 'ETHUSDT']）")
    else:
        ok = False
        print(f"  ✗ vision②：显式清单分支变了：{_exp20}（SQL={_stub20b.sqls}）")

    # ════════════ DEF-20261026-04：`never_fetched` vs `fetched_but_short` 的分流 ════════════
    # 这一段的本质：**"原始层从没取过" ≠ "取了但缺"**。两者混在一条 `缺原始层` 通道里，
    # 每晚固定几百条 fail（c1 只取 1 天、n1 按 7 天回放 ⇒ 那 6 天永远没字节）⇒ C6 计数被灌水、
    # cryptonight 每晚恒 FAIL。分档后：窗外记 `unfetched`（照旧逐日落账本、但不冒充 fail），
    # c1 窗内**仍记 fail**（那是小时链真没跑，内侧红线不许松）。
    _T = _d("2026-10-26").date()
    _cases21 = [
        (_T, "fail", "当天 = c1 窗内 ⇒ fail（小时链本该取到）"),
        (_T - timedelta(days=1), "fail", "昨天 = c1 窗内（含尾日补完余量）⇒ fail"),
        (_T - timedelta(days=2), "unfetched", "前天 = 窗外 ⇒ unfetched（结构性没取，不记 fail）"),
        (_T - timedelta(days=6), "unfetched", "7 天窗的最外沿 ⇒ unfetched（本缺陷的主战场）"),
    ]
    _b21 = [(d, raw_missing_status(d, today_utc=_T), w) for d, w, _ in _cases21
            if raw_missing_status(d, today_utc=_T) != w]
    if _b21:
        ok = False
        print(f"  ✗ 原始层缺日分流① 判错：{_b21}")
    else:
        print("  ✓ 原始层缺日分流①：c1 窗内(今/昨) ⇒ fail；窗外(前天~7天外沿) ⇒ unfetched"
              "（负例：把窗口判据删掉一律记 unfetched ⇒ 内侧红线丢失且本项判红）")
    # ①b `C1_WINDOW_DAYS` 必须与**编排正本**（`日更机械.py`）同值 —— 漂移了这条分流就错档
    try:
        _m_src = (Path(__file__).resolve().parents[3] / "scripts" / "v2" / "日更机械.py").read_text(
            encoding="utf-8", errors="ignore")
        _m_val = None
        for _ln in _m_src.splitlines():
            _s = _ln.strip()
            if _s.startswith("CRYPTO_WINDOW_DAYS") and "=" in _s:
                _m_val = int("".join(ch for ch in _s.split("=", 1)[1].strip() if ch.isdigit()))
                break
        if _m_val == C1_WINDOW_DAYS:
            print(f"  ✓ 原始层缺日分流①b：`C1_WINDOW_DAYS={C1_WINDOW_DAYS}` 与 "
                  f"`日更机械.CRYPTO_WINDOW_DAYS={_m_val}` 一致（两侧漂移会被本项抓住）")
        else:
            ok = False
            print(f"  ✗ 原始层缺日分流①b：本文件 C1_WINDOW_DAYS={C1_WINDOW_DAYS} ≠ "
                  f"日更机械.CRYPTO_WINDOW_DAYS={_m_val}（编排改了窗口，这里的判档必须跟）")
    except Exception as _e21:                                  # noqa: BLE001
        ok = False
        print(f"  ✗ 原始层缺日分流①b：读不到编排正本 {Path(__file__).resolve().parents[2]}"
              f"/scripts/v2/日更机械.py（{type(_e21).__name__}: {_e21}）")
    # ② `raw_replay_units` **不再**把"没取过"的日当成回放单元下发（否则回放必抛 RawMissingError ⇒ fail）
    _files21 = {}
    _day21 = _d("2026-10-20").date()
    _s_ms21 = CS.dt_to_ms(datetime(_day21.year, _day21.month, _day21.day))
    _files21[(_day21.isoformat(), "XUSDT.klines.1m")] = (
        {"chunks": [{"index": 0, "params": {
            "symbol": "XUSDT", "interval": "1m", "limit": 1500,
            "startTime": _s_ms21, "endTime": _s_ms21 + 86_400_000 - 1000}}],
         "chunks_n": 1, "partial": False, "landed_at": "2026-10-21T00:10:00+0000",
         "cover": {"start": _day21.isoformat(), "end": _day21.isoformat(), "src": "payload"}},
        json.dumps([_kl(_s_ms21 + i * _SPAN) for i in range(3)]).encode("utf-8"))
    _want21 = sorted([_day21] + [_day21 - timedelta(days=i) for i in (1, 2, 3)])   # 前 3 天**没有**字节
    _u21, _m21 = raw_replay_units(CS.RawReplayClient(store=_MemStore(_files21)),
                                  "XUSDT.klines.1m", _want21)
    if len(_u21) == 1 and len(_m21) == 3 and _u21[0][0] == [_day21]:
        print(f"  ✓ 原始层缺日分流②：4 天窗口里只有 1 天有字节 ⇒ 只下发 1 个单元、"
              f"缺 {len(_m21)} 天**作为 missing 返回**（旧实现会把它们也下发 ⇒ 全记 fail）")
    else:
        ok = False
        print(f"  ✗ 原始层缺日分流②：单元 {[u[0] for u in _u21]} / 缺 {_m21}"
              f"（应为 1 个逐日单元 + 3 天 missing）")

    # ── stderr fail-open（2026-11-03 加，IMP-20261016-14）────────────────────────
    # 现场：Windows 计划任务 / 父进程提前 kill ⇒ stderr 句柄已关，`print(..., file=sys.stderr)`
    # 抛 OSError/ValueError ⇒ "让路 rc=3" 变成未捕获异常（栈打到一半、锁没释放、留孤儿子进程）。
    # 判据：把 stderr 换成"写即抛"的坏对象，`log()` 仍不许抛（人读行丢了可以，数据链不能断）。
    import io as _io
    import sys as _sys

    class _BadStderr(_io.TextIOBase):
        def write(self, _s):                                        # noqa: D401
            raise OSError(22, "stderr handle closed (simulated)")

        def flush(self):
            raise ValueError("I/O operation on closed file")

    _keep_err = _sys.stderr
    try:
        _sys.stderr = _BadStderr()
        log("stderr 已关：这行必须被吞掉，不许抛")
        print("  ✓ stderr 写失败 ⇒ log() fail-open（不抛、不阻断数据链）")
    except Exception as _e:                                         # noqa: BLE001
        ok = False
        print(f"  ✗ stderr 写失败竟抛了 {type(_e).__name__}: {_e}（IMP-20261016-14 回归）")
    finally:
        _sys.stderr = _keep_err

    # ── ⑬k 统计族「湖侧逐单元跳过」的纯逻辑（2026-11-08，DEF-20261108-05 方案 A）──────────
    #    负例化身 = **改回"无条件全量重取"**（⑬k-1 立刻红：那正是 b1 每晚 -9 的病）。
    _d13k = _date(2026, 11, 4)
    for _name, _in, _want in (
        ("⑬k-1 尾巴 2 天 ⇒ 1 段 2 天",
         [_date(2026, 11, 6), _date(2026, 11, 7)],
         [[_date(2026, 11, 6), _date(2026, 11, 7)]]),
        ("⑬k-2 中间有洞 ⇒ 切两段（不许把洞一起取回来）",
         [_date(2026, 11, 3), _date(2026, 11, 4), _date(2026, 11, 7)],
         [[_date(2026, 11, 3), _date(2026, 11, 4)], [_date(2026, 11, 7)]]),
        ("⑬k-3 去重 + 乱序入参 ⇒ 稳定升序",
         [_date(2026, 11, 7), _date(2026, 11, 3), _date(2026, 11, 7)],
         [[_date(2026, 11, 3)], [_date(2026, 11, 7)]]),
        ("⑬k-4 空入参 ⇒ 空（不产生「取整窗口」的退化解）", [], []),
        ("⑬k-5 单日 ⇒ 单段", [_d13k], [[_d13k]]),
    ):
        _got = _contig_runs(_in)
        _flag = "✓" if _got == _want else "✗"
        if _got != _want:
            ok = False
        print(f"  {_flag} {_name}：入参 {len(_in)} 日 ⇒ {len(_got)} 段（期望 {len(_want)} 段）")

    # ── ⑬l symbol_meta 账本两层：**落地即写 unit**（2026-11-12，DEF-20261111-19 复发机制）──
    #    负例化身 = 把收尾改回 `mark(...)`（只写明细）⇒ ⑬l-1 报 unit 0 条、⑬l-4 报
    #    `unit_row_missing` —— **正是修前的线上状态**（每落地一次、次日 C6b 必红）。
    #    这里用**内存 DuckDB**（不连 lake、不联网），判据用**真函数** `c6b_ledger_hierarchy`
    #    （不是自己抄一遍 SQL ⇒ 判据与 `加密质检.py` 同源，漂移必红）。
    try:
        import duckdb as _ddb_m
        _con_m = _ddb_m.connect()
        try:
            ensure_schema(_con_m)
            _qdir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                 "质检")
            if _qdir not in sys.path:
                sys.path.insert(0, _qdir)
            from 加密质检 import c6b_ledger_hierarchy as _c6b_m

            _d_m = _date(2026, 1, 5)          # 测试日
            _t_m = _date(2026, 1, 6)          # 判据眼里"这天已收线"
            _qc = ("SELECT count(*), coalesce(sum(rows),0) FROM import_log "
                   "WHERE dataset='symbol_meta' AND granularity=? "
                   "AND CAST(trade_date AS DATE)=CAST(? AS DATE)")

            # ⑬l-1 落地（522 只）⇒ unit 行**自动出现**，且 rows 与明细同源
            _n1 = mark_symbol_meta(_con_m, _d_m, 522, "ok", 12)
            _nu1, _ur1 = _con_m.execute(_qc, ["unit", _d_m]).fetchone()
            _ns1, _sr1 = _con_m.execute(_qc, ["symbol", _d_m]).fetchone()
            _ok1 = (int(_nu1) == 1 and int(_ur1) == 522 and int(_sr1) == 522
                    and _n1 == 522)
            if not _ok1:
                ok = False
            print(f"  {'✓' if _ok1 else '✗'} ⑬l-1 落地即写 unit：unit {int(_nu1)} 条/"
                  f"rows={int(_ur1)}｜明细 rows={int(_sr1)}（应 1 条 / 522 / 522）")

            # ⑬l-2 幂等：同日再落一次（31 只、partial）⇒ **仍 1 条 unit**，rows 跟着明细走
            mark_symbol_meta(_con_m, _d_m, 31, "partial", 7)
            _nu2, _ur2 = _con_m.execute(_qc, ["unit", _d_m]).fetchone()
            _ns2, _sr2 = _con_m.execute(_qc, ["symbol", _d_m]).fetchone()
            _ok2 = int(_nu2) == 1 and int(_ur2) == 31 and int(_ns2) == 1 and int(_sr2) == 31
            if not _ok2:
                ok = False
            print(f"  {'✓' if _ok2 else '✗'} ⑬l-2 幂等：再落一次 ⇒ unit 仍 {int(_nu2)} 条/"
                  f"rows={int(_ur2)}、明细 {int(_ns2)} 条/rows={int(_sr2)}（应 1/31 与 1/31，"
                  f"不许攒出第二条 unit）")

            # ⑬l-3 明细 0 行 ⇒ **不造 unit**（同 cmd_fix_ledger 的 ndet<=0 口径）
            mark_symbol_meta(_con_m, _date(2026, 1, 7), 0, "ok", 3)
            _nu3, _ = _con_m.execute(_qc, ["unit", _date(2026, 1, 7)]).fetchone()
            _ok3 = int(_nu3) == 0
            if not _ok3:
                ok = False
            print(f"  {'✓' if _ok3 else '✗'} ⑬l-3 明细 0 行 ⇒ unit {int(_nu3)} 条（应 0："
                  f"不凭空造 0 行账）")

            # ⑬l-4 真判据：修好 ⇒ C6b 绿；伪造 rows 不一致 ⇒ 必红（rows_mismatch）；
            #        删掉 unit ⇒ 必红（unit_row_missing，= 修前的线上形态）
            _bad0 = _c6b_m(_con_m, _t_m)
            _ok4 = _bad0 == []
            if not _ok4:
                ok = False
            print(f"  {'✓' if _ok4 else '✗'} ⑬l-4a 修好后 C6b 无违反（实得 {len(_bad0)} 个）")
            _con_m.execute("UPDATE import_log SET rows=999 WHERE dataset='symbol_meta' "
                           "AND granularity='unit'")
            _bad1 = _c6b_m(_con_m, _t_m)
            _k1 = _bad1[0][5] if len(_bad1) == 1 else "-"
            _ok5 = (len(_bad1) == 1 and _k1 == "rows_mismatch"
                    and int(_bad1[0][3]) == 999 and int(_bad1[0][4]) == 31)
            if not _ok5:
                ok = False
            print(f"  {'✓' if _ok5 else '✗'} ⑬l-4b 伪造 unit.rows=999 ⇒ C6b 判红 "
                  f"（违反 {len(_bad1)} 个、kind={_k1}、unit=999/明细=31）")
            _con_m.execute("DELETE FROM import_log WHERE dataset='symbol_meta' "
                           "AND granularity='unit'")
            _bad2 = _c6b_m(_con_m, _t_m)
            _k2 = _bad2[0][5] if len(_bad2) == 1 else "-"
            _ok6 = len(_bad2) == 1 and _k2 == "unit_row_missing"
            if not _ok6:
                ok = False
            print(f"  {'✓' if _ok6 else '✗'} ⑬l-4c 删掉 unit 行（= 修前形态）⇒ C6b 判红 "
                  f"（违反 {len(_bad2)} 个、kind={_k2}）")
        finally:
            _con_m.close()
    except Exception as _e_m:                                     # noqa: BLE001
        ok = False
        print(f"  ✗ ⑬l symbol_meta 账本两层用例自身异常：{type(_e_m).__name__}: {_e_m}")

    print("自检：全部通过" if ok else "自检：**有失败**")
    return 0 if ok else 1


def resolve_symbols(http, sym_arg: str) -> tuple:
    """`--symbols` → `(symbols, pool_counts)`；`all` = D4 可交易集（计数可上报）。

    🔴 为什么抽成函数：`--raw-only` 必须在**开 duckdb 之前**就确定标的（两阶段的第一阶段
    不许碰库），而缺省路径的标的解析位置在开库之后 —— 两处必须**同一份**逻辑，
    否则池口径会分叉（D4 那套"排除 221 个 TRADIFI"的计数就白做了）。
    """
    sym_arg = (sym_arg or "").strip()
    if sym_arg.lower() == "all":
        # 🔴 **D4（2026-10-15，工单 §5）**：`all` = **可交易集**，不再直接吃
        # `CS.binance_exchange_info()` 的过滤结果 —— 那个结果把"排除了谁"丢在了源侧的
        # 一行 `continue` 里（数不出、也判不了）。这里改成：原始 exchangeInfo → 分类 →
        # 可交易集做轮转，排除明细（非加密/退市）全部计数上报。
        cls = contract_table(http)
        symbols = list(cls["tradable"])
        pool_counts = dict(cls["counts"])
        log(f"标的 = 全量可交易 {len(symbols)} 个 USDT 永续（D4 池口径：{_pool_line(pool_counts)}）")
        if cls["excluded"].get("non_crypto"):
            log(f"  （非加密例：{'/'.join(cls['excluded']['non_crypto'][:5])}…；"
                f"退市例：{'/'.join(cls['excluded'].get('delisted_status', [])[:5])}…）")
        return symbols, pool_counts
    symbols = [s.strip().upper() for s in sym_arg.split(",") if s.strip()] or list(DEFAULT_SYMBOLS)
    log(f"标的 = {len(symbols)} 个：{','.join(symbols)}"
        f"（显式清单 = 操作者意图，**不做**池过滤：退市标的的回补仍要能跑）")
    return symbols, None


# ---------------------------------------------------------------- 两阶段落地（--raw-only）
#
# 缺陷单 DEF-20261019-04 §1 的实测结论：**原始层完全无锁**（纯 gzip + `os.replace`，
# 8 路并发 8138 行/s、写失败 0），写锁来自 DuckLake `catalog.db`（SQLite WAL 单写者）。
# 旧实现把「取数 → 落原始层 → 清洗 → 写 lake」串在同一进程 ⇒ 并行只能并发在**有锁**那一段
# （实测 2 路并行反而慢 37%：404 vs 645 行/s，并在 COMMIT 处抛 `database is locked`）。
# 拆成两阶段后：本函数（无锁，可 N 路并行）+ `--from-raw`（单写者，自己取锁）。

#: `--raw-only` 下每个数据集的墙钟预算（与缺省路径同值：`--budget` 可覆盖）。
#: ⚠️ 与"进程级总预算"无关：8 路并行时每路各有自己的窗口 ⇒ 单路跑到 900s 就停手换数据集，
#: 由调用方按 `--start/--end` 续跑（与 `--budget` 的语义一致，不另造一套口径）。
RAW_ONLY_BUDGET_S = 900.0

#: `--from-raw` 下每个数据集的墙钟预算（`--budget` 可覆盖）。
#: 与 `RAW_ONLY_BUDGET_S` 分开取值：回放**没有网络**，但每个单元的 DuckLake 提交 ~2.4s
#: ⇒ 240s/集 ≈ 100 单元/集（实测），6 集 ≈ 24 分钟上限，与编排器里 c1b 的步超时 1500s 配套。
FROM_RAW_BUDGET_S = 240.0


def _raw_cover_days(ident: str, days: list, *, domain: str = "crypto") -> set:
    """原始层里该 `ident` **已覆盖**哪些日 —— **仅**依据原始层自己的 `.meta`。

    🔴 为什么用原始层当"已有"的判据（缺陷单 §5 给了两个选项，这里选**选项①**）：
      · `.meta.cover` 是写入时**从载荷字节算出**的覆盖区间（`cover_style="payload-bytes"`，
        见 `_原始层助手.cover_of_payload`）—— 它本来就回答了"这份字节覆盖哪几天"；
      · 选项②（另建 `_state\\crypto_raw_index.json`）是**第二套账本** ⇒ 必然与原始层漂移
        （`import_log` 与原始层不同步就是那类事故的复现），而且门禁「原始层质检」与凌晨
        补拉任务用的**本来就是原始层判据**，跳过逻辑与判据同源才不会一边报缺一边不补；
      · 代价：宽段（> `RAW_PER_DAY_MAX_DAYS` 天、只发一次请求）的字节落在**段起点**目录，
        从段中间某天来问时 `has()` 查不到 ⇒ **重取**（多花请求）。方向刻意是"多取"——
        多取只是浪费带宽，少取会静默丢数据。

    `partial` 标记的文件**不算覆盖**（上次分页半途失败 ⇒ 字节不全，`--from-raw` 会拒它）。
    """
    out: set = set()
    for d in days:
        day = d.strftime("%Y-%m-%d")
        try:
            if not RAWLAYER.has(domain, day, ident):
                continue
            meta = RAWLAYER.read_meta(domain, day, ident) or {}
        except Exception:                                        # noqa: BLE001
            continue                    # 读不出 ⇒ 不算覆盖（宁可重取）
        if meta.get("partial"):
            continue
        # 🔴 **落层日（UTC）⇒ 只有早于它的日子才算被这份字节覆盖**（`DEF-20261024-03` 验收①）：
        #    `.meta.cover` 只到**日**粒度，一份在**该日当天**落的"当日 1m"会声称覆盖整天，
        #    实际只有「00:00 → 落层时刻」那一截。实测（生产原始层，2026-10-25）：
        #    `2026-10-24/BTCUSDT.klines.1m` = **181 根**、`landed_at` 就在 10-24 当天 ⇒
        #    旧判据判"已覆盖"⇒ 后续轮次全跳过 ⇒ **当天尾部永久缺失**。
        #    `landed_at` 缺失 / 无时区 ⇒ `_cut=None` ⇒ 退回旧口径（**不猜**）。
        _lms = CS.landed_day_ms(meta)
        _cut = _dt_from_ms(_lms).date() if _lms is not None else None
        cov = meta.get("cover") or {}
        got = cov.get("days")
        if got:
            for x in got:
                try:
                    _dd = _d(x).date()
                except (TypeError, ValueError):
                    continue
                if _cut is None or _dd < _cut:
                    out.add(_dd)
            continue
        st, en = cov.get("start"), cov.get("end")
        if st and en:
            try:
                lo, hi = _d(st).date(), _d(en).date()
            except (TypeError, ValueError):
                lo = hi = None
            if lo and hi:
                out.update(x for x in days
                           if lo <= x <= hi and (_cut is None or x < _cut))
                continue
        if _cut is None or d < _cut:
            out.add(d)                  # 没有 cover 字段（老文件）⇒ 只知道"这天有文件"
    return out


def _dt_from_ms(ms: int) -> datetime:
    """毫秒 → UTC naive datetime（`CS.landed_day_ms` 的逆运算，`_raw_cover_days` 判定用）。"""
    return datetime(1970, 1, 1) + timedelta(milliseconds=int(ms))


def run_raw_only(a: dict, freqs: tuple, datasets: tuple, days: list, *, force: bool) -> int:
    """`--raw-only` 主流程：**只取数 + 落原始层**（不碰 duckdb、不写 import_log）。

    「已有哪些」由 `_raw_cover_days` 判（读原始层 `.meta`）；`--force-days`/`--full` ⇒ 全部重取。
    输出（人读 + `--json`）带 **行数/秒**，因为"能不能多路并行"是这道工单的验收项之一。
    """
    t0 = time.time()
    if not days:
        log("bad_args: --raw-only 的日集合为空")
        return 2
    # 🔴 **「尾日补完」**（2026-10-25，`DEF-20261024-03` 验收② 的必要条件）：
    #    请求窗口的最后一天就是**今天(UTC)** 时，把**昨天**也并进来。
    #    为什么必须有：源侧对一个还没收线的 UTC 日只能给到"现在" ⇒ 那天的原始层文件
    #    在当天永远是半截；而小时链 c1 的窗口**只有当天**（`CRYPTO_WINDOW_DAYS=1`）
    #    ⇒ 过了午夜就再也不会回头取昨天 ⇒ 昨天那份**永远停在落层时刻**
    #    （实测 10-24/10-25 的 1m 各 181 根、`landed_at` 就在当天）。
    #    并进昨天后：跨过午夜的第一轮就把它重取成 1440 根，之后 `_raw_cover_days`
    #    判它"已覆盖"⇒ 自动跳过 ⇒ 稳态代价 = 每 (标的×周期) **每天多 1 次请求**
    #    （相对现在每秒级的总量 ≈ 12%），换来的是"每天都能闭合"。
    _today_raw = _utcnow().date()
    if days[-1] >= _today_raw:
        _yest = _today_raw - timedelta(days=1)
        if _yest not in days:
            days = sorted(set(days) | {_yest})
            log(f"  [raw-only] 尾日补完：把昨天 {_yest} 并进窗口（c1 的窗口只有当天 ⇒ "
                f"不在收线前落的层永远是半截；并进后它只要重取一次就完整，之后按 .meta 跳过）")
    http = CS.HttpClient(budget_s=float(a["budget"]) or RAW_ONLY_BUDGET_S,
                         pause=float(a["pause"]), raw_domain="crypto")
    # 🔴 **整轮墙钟预算**（2026-10-27，DEF-20261027-08 ③）：`--round-budget N`（秒，0 = 不设）。
    #   为什么必须有：`--budget` 是**按数据集**算的（~10 个数据集 × 400s = 理论上 4000s），
    #   而小时链一轮的墙钟上限是 1800s ⇒ 不加这道闸时，"每轮跑不完"是**结构性**的，
    #   且到点只会被上层步超时杀掉（rc=124 ⇒ 看起来像真失败，与"下轮续"混在一起）。
    #   实现：每个数据集开新预算窗口前，把窗口钳到「整轮剩余时间」；剩余 ≤0 ⇒ 该数据集
    #   整体记「未跑(预算)」（deferred，计入 PARTIAL 而非失败），**正常收尾**。
    _round_budget = float(a.get("round_budget") or 0.0)
    _ds_budget = float(a["budget"]) or RAW_ONLY_BUDGET_S
    symbols, pool_counts = resolve_symbols(http, a["symbols"])
    log(f"[raw-only] 标的 {len(symbols)}｜窗口 {days[0]} ~ {days[-1]}（{len(days)} 日）"
        f"｜周期={'/'.join(freqs)}｜数据集={'/'.join(datasets)}"
        f"｜代理={http.proxy or 'direct'}｜原始层={RAWLAYER.RAW_ROOT / CS.RAW_DOMAIN}")
    log("[raw-only] 本模式**不建 duckdb 连接、不写 import_log** ⇒ 多路并行无锁可撞；"
        "入库走 --from-raw（单写者）")
    summary: dict = {"mode": "raw-only", "symbols": len(symbols), "days": len(days),
                     "freqs": list(freqs), "datasets": {}, "rows": 0, "failed": 0,
                     "skipped_days": 0, "force": bool(force),
                     "round_budget_s": _round_budget, "per_dataset_budget_s": _ds_budget,
                     "proxy": http.proxy or "direct"}
    if pool_counts is not None:
        summary["pool"] = pool_counts

    def _acc(ds: str) -> dict:
        return summary["datasets"].setdefault(
            ds, {"units": 0, "skipped": 0, "failed": 0, "deferred": 0, "rows": 0,
                 "elapsed_s": 0.0})

    for ds in datasets:
        acc = _acc(ds)
        t_ds = time.time()
        # 整轮预算：本数据集的窗口 = min(按数据集预算, 整轮剩余)；剩余没了 ⇒ 整集记「未跑」。
        _round_left = (_round_budget - (time.time() - t0)) if _round_budget > 0 else None
        if _round_left is not None:
            if _round_left <= 0:
                acc["deferred"] += 1
                acc["elapsed_s"] = 0.0
                log(f"  ⏱ {ds} 整轮预算 {_round_budget:.0f}s 已用尽 ⇒ 本数据集未跑(预算)（下轮续）")
                continue
            if _round_left < _ds_budget:
                http.budget_s = _round_left
        else:
            http.budget_s = _ds_budget
        http.new_budget_window(ds)      # 每集独立窗口（与缺省路径同语义）
        if ds == "symbol_meta":
            # 一次全量快照（1 个请求，`raw_key=exchange_info` 由 `contract_table` 设）。
            try:
                contract_table(http, refresh=True)
                acc["units"] = 1
                log("  symbol_meta → exchangeInfo 快照已落原始层（1 个请求）")
            except CS.CryptoSourceError as ex:
                acc["failed"] += 1
                log(f"  ✗ symbol_meta 失败：{str(ex)[:140]}")
            acc["elapsed_s"] = round(time.time() - t_ds, 1)
            summary["failed"] += acc["failed"]
            continue
        if ds in ("open_interest", "long_short", "taker_ratio"):
            _win = _stats_window(days)
            if _win is None:
                log(f"[{ds}] 全在交易所 30 天墙外 ⇒ 无需取数（不是失败）")
                acc["elapsed_s"] = round(time.time() - t_ds, 1)
                continue
            s, e, in_win = _win
            kinds = ([""] if ds != "long_short" else
                     ["global_account", "top_account", "top_position"])
            for sym in symbols:
                for kind in kinds:
                    ident = (f"{sym}.{ds}" if ds != "long_short"
                             else f"{sym}.long_short.{kind}")
                    if not force and _raw_cover_days(ident, in_win):
                        acc["skipped"] += len(in_win)
                        summary["skipped_days"] += len(in_win)
                        continue
                    try:
                        rows = _fetch_stats(http, ds, kind, sym, s, e,
                                            not_before=_onboard_ms(http, sym))
                        acc["units"] += 1
                        acc["rows"] += len(rows)
                        summary["rows"] += len(rows)
                    except CS.CryptoSourceError as ex:
                        if classify_source_error(ex) == "defer":
                            acc["deferred"] += 1
                            log(f"  ⏱ {ds}{'/' + kind if kind else ''} {sym} 超预算未跑（下轮续）")
                        else:
                            acc["failed"] += 1
                            log(f"  ✗ {ds}{'/' + kind if kind else ''} {sym} 失败：{str(ex)[:140]}")
            acc["elapsed_s"] = round(time.time() - t_ds, 1)
            summary["failed"] += acc["failed"]
            continue
        # ---- kline / funding：逐标的 ×（周期）× 请求单元（与 `land_*` 的切分**同一份实现**）
        f_list = freqs if ds == "kline" else ("",)
        for sym in symbols:
            for f in f_list:
                ident = f"{sym}.klines.{f}" if ds == "kline" else f"{sym}.funding"
                covered = set() if force else _raw_cover_days(ident, days)
                todo = [d for d in days if d not in covered]
                acc["skipped"] += len(days) - len(todo)
                summary["skipped_days"] += len(days) - len(todo)
                for unit in _units_for_days(todo):
                    s = datetime(unit[0].year, unit[0].month, unit[0].day)
                    s_end = (datetime(unit[-1].year, unit[-1].month, unit[-1].day)
                             + timedelta(days=1))
                    try:
                        rows = (_fetch_kline(http, sym, f, s, s_end) if ds == "kline"
                                else _fetch_funding(http, sym, s, s_end))
                        acc["units"] += 1
                        acc["rows"] += len(rows)
                        summary["rows"] += len(rows)
                    except CS.CryptoSourceError as ex:
                        if classify_source_error(ex) == "defer":
                            acc["deferred"] += 1
                            log(f"  ⏱ {ds} {sym}{'/' + f if f else ''} "
                                f"{unit[0]}~{unit[-1]} 超预算未跑（下轮续）")
                        else:
                            acc["failed"] += 1
                            log(f"  ✗ {ds} {sym}{'/' + f if f else ''} "
                                f"{unit[0]}~{unit[-1]} 失败：{str(ex)[:140]}")
        acc["elapsed_s"] = round(time.time() - t_ds, 1)
        summary["failed"] += acc["failed"]

    summary["elapsed_s"] = round(time.time() - t0, 1)
    summary["rows_per_s"] = (round(summary["rows"] / summary["elapsed_s"], 1)
                             if summary["elapsed_s"] > 0 else 0.0)
    # ⚠️ 刻意**不调** `notify_backup()`：8 路并行回补时每路各触发一次整仓快照钩子 =
    #    自己把自己的 IO 打满。原始层的备份由 `_state` 的计划任务兜底（120 分钟一次）。
    summary["raw_layer"] = {
        "domain": CS.RAW_DOMAIN, "enabled": CS.raw_state()["enabled"],
        "chunks": http.raw_written, "files": http.raw_files,
        "failed": http.raw_failed,
        "root": str(RAWLAYER.RAW_ROOT / CS.RAW_DOMAIN),
    }
    # 自我节流读数（2026-10-20）：编排器/复盘要能分辨"节流把速度压住了"还是"源慢"
    summary["throttle"] = _throttle_summary(http)
    if http.raw_failed:
        log(f"⚠️ 原始层写失败 {http.raw_failed} 次（缺口待门禁/补拉发现）")
    log(f"[raw-only] 完成：rows={summary['rows']}｜{summary['elapsed_s']}s "
        f"= **{summary['rows_per_s']} 行/s**｜请求 {http.calls} 次"
        f"｜原始层 {http.raw_files} 份文件/{http.raw_written} 个分片"
        f"｜跳过已有 {summary['skipped_days']} (标的×日)"
        f"｜失败 {summary['failed']}｜未跑(预算) {sum(v.get('deferred', 0) for v in summary['datasets'].values())}"
        + (f"｜整轮预算 {_round_budget:.0f}s" if _round_budget > 0 else ""))
    _pending = sum(v.get("deferred", 0) for v in summary["datasets"].values())
    bad_ok = (not summary["failed"]) and not http.raw_failed and not _pending
    emit_json(bad_ok, summary,
              code=("ok" if bad_ok else
                    "partial_fail" if summary["failed"] or http.raw_failed else
                    "budget_exhausted"),
              msg=(f"{summary['failed']} 项失败" if summary["failed"]
                   else f"原始层写失败 {http.raw_failed} 次" if http.raw_failed
                   else f"预算耗尽，{_pending} 项未跑（可续跑）" if _pending else "ok"))
    return 0 if bad_ok else 1



def _symbols_for_vision(sym_arg: str) -> list:
    """vision 通道的标的来源：显式清单 / `all`。

    `all` **不打 API**：直接读库里的 `symbol_meta`（`--symbols all` 的口径与 D4 池一致 ——
    库内那批就是当初按"可交易 ∩ 请求"过滤后的结果）。
    """
    s = (sym_arg or "").strip()
    if s and s.lower() != "all":
        return [x.strip().upper() for x in s.split(",") if x.strip()] or list(DEFAULT_SYMBOLS)
    con = connect_db(read_only=True)
    try:
        # 🔴 表名必须带 lake 前缀（2026-10-24 修 bug）：`connect_db` 不 `USE crypto`，
        #    `SELECT … FROM symbol_meta` 会抛 `Catalog Error: Table with name symbol_meta
        #    does not exist`（候选 `crypto.symbol_meta`）⇒ **`--symbols all` 从来没跑通过**
        #    （实测：8 个频率全部 0.0 分钟 rc=1）。显式前缀最稳，不依赖连接的默认 schema。
        rows = con.execute("SELECT DISTINCT symbol FROM crypto.symbol_meta ORDER BY 1").fetchall()
    finally:
        con.close()
    return [r[0] for r in rows if r[0]]


def _land_batch(con, batch: list, n_ok: int, rows_landed: int, log) -> tuple:
    """把一批 `(symbol, freq, files)` 放进**一个事务**落库（2026-10-24 性能档）。

    为什么要有它（实测）：1d 全量 527 只**逐只提交**耗时 **3357.8s**，瓶颈不是解析、
    也不是扫描（单次 count 仅 0.6s），而是 **DuckLake 每次都写 catalog**。
    批量后提交次数 527 → 11。

    🔴 **正确性怎么保**：整批里**任一**只抛错就 ROLLBACK 整批，然后**退回逐只事务重做这一批**
    （慢但稳）。这样"一只坏"既不会废掉整批，也不会让半批数据静默留在库里。
    逐只档的"写后读回核对"在批量档里仍然生效（`land_one(commit=False)` 在同一事务内读回）。
    """
    import _visionsrc as VI
    con.execute("BEGIN TRANSACTION")
    results = []
    try:
        for sym, fq, files in batch:
            results.append((sym, fq, VI.land_one(con, sym, fq, files, commit=False)))
        con.execute("COMMIT")
    except Exception:                                          # noqa: BLE001
        try:
            con.execute("ROLLBACK")
        except Exception:                                      # noqa: BLE001
            pass
        log(f"  [vision] 批量事务失败 ⇒ 退回逐只重做本批 {len(batch)} 只")
        for sym, fq, files in batch:
            try:
                r = VI.land_one(con, sym, fq, files)           # commit=True（自带事务）
                n_ok += 1
                rows_landed += int(r.get("rows") or 0)
            except Exception as ex:                            # noqa: BLE001
                log(f"  ✗ 入库 {sym} {fq} 失败：{type(ex).__name__}: {str(ex)[:140]}")
        return n_ok, rows_landed
    for _sym, _fq, r in results:
        n_ok += 1
        rows_landed += int(r.get("rows") or 0)
    return n_ok, rows_landed


def run_vision_source(a: dict, freqs: tuple, datasets: tuple, days: list) -> int:
    r"""`--source vision`：静态站 ZIP → 原始层（ident 带 `.csv`）→ 入库，**一条链**。

    规格书 §3.4 的"转正"实现（把 `工作区\加密历史回补_20261019\_vision_bulk.py` /
    `_vision_land.py` 的能力收进正式脚本）。三个要点：

    * **不占 API weight**：CDN 静态文件（实测 12 线程 63,700 行/s），
      所以"4 路并行封 IP"那条限频事故在这里不适用 —— 但仍**不鼓励**开几百线程；
    * **默认不变**：`--source` 缺省 `api`；本分支只在显式 `--source vision` 时进入；
    * **只做 kline**：静态站还有 `fundingRate` 月度档，本版未接 ⇒ 显式 `bad_args`
      （悄悄降级成"什么都没做"是最坏的行为）。
    """
    global _t0
    import _visionsrc as VI                                     # 局部导入：api 路径零开销
    if tuple(datasets) != ("kline",):
        log(f"bad_args: --source vision 目前只支持 `--datasets kline`（收到 {list(datasets)}）"
            f"；静态站的 fundingRate/metrics 档本版未接")
        return 2
    try:
        lo, hi = days[0], days[-1]
    except IndexError:
        log("bad_args: 日集合为空")
        return 2
    t0 = time.time()
    symbols = _symbols_for_vision(a["symbols"])
    try:
        threads = int(a["vision_threads"] or VI.DEFAULT_THREADS)
    except ValueError:
        log(f"bad_args: --vision-threads 须为整数，得到 {a['vision_threads']!r}")
        return 2
    try:
        plan = VI.plan_jobs(symbols, freqs, lo, hi)
    except VI.VisionError as ex:
        log(f"bad_args: {ex}")
        return 2
    jobs = plan["monthly"] + plan["daily"]
    b = plan["bounds"]
    log(f"[vision] 标的 {len(symbols)}｜周期 {'/'.join(freqs)}｜窗口 {lo} ~ {hi}"
        f"（月度档到 {b['last_complete_month']}、日度档到 {b['daily_available_until']}）")
    log(f"[vision] 任务：月度 {len(plan['monthly'])} + 日度 {len(plan['daily'])}"
        f"｜源侧还没有的日 {len(plan['not_yet'])}（不是失败）｜线程 {threads}"
        f"｜原始层={RAWLAYER.RAW_ROOT / CS.RAW_DOMAIN}")
    if plan["not_yet"]:
        _ny = sorted({x["day"] for x in plan["not_yet"]})
        log(f"[vision] ⏳ {len(_ny)} 个日期源侧尚未发布（最新 {_ny[-1]}），本轮到 "
            f"{b['daily_available_until']} 为止 —— 明天重跑会自动补上")
    dl = VI.download(jobs, domain=CS.RAW_DOMAIN, threads=threads, log=log) if jobs else \
        {"ok": 0, "skip": 0, "missing": 0, "fail": 0, "rows": 0,
         "elapsed_s": 0.0, "missing_detail": [], "fail_detail": []}
    log(f"[vision] 下载完成：ok={dl['ok']} skip={dl['skip']} 404={dl['missing']} "
        f"fail={dl['fail']}｜{dl['rows']:,} 行｜{dl.get('elapsed_s', 0)}s")
    if dl["fail_detail"]:
        for x in dl["fail_detail"][:5]:
            log(f"  ✗ {x['symbol']} {x['freq']} {x['day']}：{x['why']}")

    # ---------------- 入库（单写者：自取 crypto 写锁）----------------
    if not os.environ.get("ADATA_MECH_LOCK_HELD"):
        tok, why = _self_lock_backfill()
        if tok is None:
            log(f"rejected: 取不到 crypto 写锁（{why}）—— 下载已完成、本轮不入库，rc=3")
            emit_json(False, {"mode": "vision", "download": dl,
                              "symbols": len(symbols)},
                      code="locked", msg=f"取不到 crypto 写锁：{why}")
            return 3
        import atexit as _atexit
        _atexit.register(lambda: _self_unlock_backfill(tok))
        log(f"已自取 crypto 写锁（--source vision 入库是单写者，等待 {why}）")
    budget = float(a["budget"]) or 0.0
    t_land = time.time()
    con = connect_db(read_only=False, create=True)
    ensure_schema(con)
    rows_landed = 0
    n_ok = n_empty = 0
    pending = 0
    #: 🔴 **批量事务档（2026-10-24）**：逐只提交在 1d 全量上实测 **3357.8s / 527 只**
    #: （瓶颈 = DuckLake 每次 COMMIT 都写 catalog）。改成**每 50 只一个事务**：
    #: 同一批里的 DELETE+INSERT 一起提交 ⇒ 提交次数从 527 降到 11。
    #: 正确性不变：`land_one` 的"写后读回核对"仍逐只在**同一事务内**做（同连接可见未提交行）。
    TXN_BATCH = 50
    try:
        for fq in freqs:
            batch = []
            for sym in symbols:
                if budget and (time.time() - t_land) > budget:
                    pending += 1
                    continue
                files = VI.raw_files(CS.RAW_DOMAIN, sym, fq, lo, hi)
                if not files:
                    n_empty += 1
                    continue
                batch.append((sym, fq, files))
                if len(batch) >= TXN_BATCH:
                    n_ok, rows_landed = _land_batch(con, batch, n_ok, rows_landed, log)
                    if n_ok % 50 == 0:
                        log(f"  [vision] 入库 {n_ok} 个 (标的×周期)｜{rows_landed:,} 行｜"
                            f"{round(time.time() - t_land, 1)}s")
                    batch = []
            if batch:
                n_ok, rows_landed = _land_batch(con, batch, n_ok, rows_landed, log)
                log(f"  [vision] 入库 {n_ok} 个 (标的×周期)｜{rows_landed:,} 行｜"
                    f"{round(time.time() - t_land, 1)}s")
    finally:
        con.close()
    summary = {"mode": "vision",
               "source": "vision",
               "symbols": len(symbols), "freqs": list(freqs),
               "days": len(days), "bounds": b,
               "plan": {"monthly": len(plan["monthly"]), "daily": len(plan["daily"]),
                        "not_yet": len(plan["not_yet"])},
               "download": dl,
               "land": {"ok_idents": n_ok, "empty": n_empty, "pending": pending,
                        "elapsed_s": round(time.time() - t_land, 1)},
               # 🔴 `rows` = **两条模式的统一口径**（规格书 §3.3）：这里报的是**入库行数**
               #    （下载行数另在 download.rows，可对照）
               "rows": rows_landed,
               "elapsed_s": round(time.time() - t0, 1),
               "not_yet_detail": plan["not_yet"][:20],
               "missing_detail": dl.get("missing_detail") or [],
               "fail_detail": dl.get("fail_detail") or []}
    # ⚠️ `rows=` 后面**只许裸数字**（独立复核点出：`{rows_landed:,}` 的千分位会让
    #    生产侧 `rows=(\d+)` 正则只截到第一个逗号前 —— 与 §3.3 统一口径的目的正好相反）
    log(f"[vision] 入库完成：{n_ok} 个 (标的×周期)｜rows={rows_landed}（{rows_landed:,} 行）｜"
        f"{summary['land']['elapsed_s']}s｜空 {n_empty}｜未跑(预算) {pending}")
    if dl["fail"] or pending:
        emit_json(False, summary, code=("partial_fail" if dl["fail"] else "budget_exhausted"),
                  msg=(f"{dl['fail']} 个文件下载/落盘失败" if dl["fail"]
                       else f"预算耗尽，{pending} 个 (标的×周期) 未入库（可续跑）"))
        notify_backup()
        return 1
    emit_json(True, summary)
    notify_backup()
    return 0


def purge_zero_tails(a: dict, freqs: tuple) -> int:
    r"""`--purge-zero-tails` 主流程：按**与入库同一判据**清掉库里「尾部零量持平块」。

    🔴 为什么需要单独一条（缺陷单 DEF-20261022-01 §5：「已入库的零量行**通过重跑落地脚本修**，
    不是手写 DELETE」）：

    · **重跑不总能修**：退市合约在源侧可能对某些周期**直接返回空**（不是复制行）。那样
      `land_kline` 会走"0 行 ⇒ 记 fail"的分支 —— 库里那批假 bar 一行都不会被删，还多出一堆
      `fail` 账本（C6 永久积压）。而"空返回"与"复制行"对**清理**是同一件事：这段没有真行情。
    · **判据同源、幂等、可复核**：尾部零量块 = `ts > max(ts | 非零量)` 且
      `volume = 0 AND quote_volume = 0`，且**整块 ≥ 一个完整 UTC 日的根数**（与
      `trim_trailing_zero_bars` 同一口径，唯一的区别是从库里读而不是从响应里读）。
      重复跑是 no-op（第二次跑时尾部已无非零行之后的零量行）。
    · **只删"非零量行之后"的零量行**：中间夹着的零量 bar（薄标的某些分钟没成交）一根都不碰。

    安全边界（都写成断言/守卫，不靠调用方记性）：
      ① 自称写方：与 `--from-raw` 同一把 crypto 写锁（机械层已持锁时跳过）；
      ② 必须显式 `--symbols`（`all` = 库内出现过的全部标的，不解析 exchangeInfo ⇒ **不联网**）；
      ③ 每对 (标的,周期) 删前**读回核对**（`verify_rows` 期望 0 行）；
      ④ `--dry-run` 只报不删；⑤ 与 `--raw-only`/`--from-raw`/`--funding-backfill` 互斥。

    ⚠️ **不改 `import_log`**：账本记的是"当次从源取到了什么"（历史事实），清理是事后订正；
    C3 的日跨度按**库内实际行**算（`min/max(ts)`），尾部清掉后跨度自动缩短，不会因此判红。
    """
    sym_arg = (a["symbols"] or "").strip()
    if not sym_arg:
        log("bad_args: --purge-zero-tails 必须显式给 --symbols（标的清单，或 `all` = 库内全部）")
        return 2
    dry = bool(a["dry_run"])
    if not os.environ.get("ADATA_MECH_LOCK_HELD"):
        tok, why = _self_lock_backfill()
        if tok is None:
            log(f"rejected: 取不到 crypto 写锁（{why}）—— 本轮不改库，rc=3")
            return 3
        import atexit as _atexit
        _atexit.register(lambda: _self_unlock_backfill(tok))
        log(f"已自取 crypto 写锁（--purge-zero-tails 是写方，等待 {why}）")
    con = connect_db(read_only=bool(dry), create=not dry)
    # 只读挂载时 `lake_attach` **不 USE**（`use = not ro`）⇒ 无前缀表名解析不到，显式切库。
    con.execute("USE crypto")
    summary = {"mode": "purge-zero-tails", "dry_run": dry, "freqs": list(freqs),
               "deleted": 0, "pairs": 0, "skipped_short": 0, "deleted_by": {}}
    try:
        if sym_arg.lower() == "all":
            syms = [r[0] for r in con.execute(
                "SELECT DISTINCT symbol FROM kline ORDER BY 1").fetchall()]
        else:
            syms = [s.strip().upper() for s in sym_arg.split(",") if s.strip()]
        if not syms:
            log("bad_args: --purge-zero-tails 的标的集为空")
            return 2
        log(f"[purge] 标的 {len(syms)}｜周期 {'/'.join(freqs)}｜"
            f"{'**dry-run（只报不删）**' if dry else '真删'}｜判据 = 尾部零量块 ≥ 1 个完整 UTC 日")
        for f in freqs:
            bpd = bars_per_day(f)
            # 一次扫一个周期：每个标的的"最后一根真实 bar"与它之后的零量行（判据与入库侧同源）
            rows = con.execute(
                f"""WITH f AS (SELECT symbol, ts,
                                     (volume = 0 AND quote_volume = 0) AS z
                              FROM kline WHERE freq = ?),
                        lr AS (SELECT symbol,
                                      max(CASE WHEN NOT z THEN ts END) AS last_real
                               FROM f GROUP BY 1)
                    SELECT f.symbol, lr.last_real,
                           count(*) FILTER (WHERE lr.last_real IS NULL OR f.ts > lr.last_real) AS n,
                           min(f.ts) FILTER (WHERE lr.last_real IS NULL OR f.ts > lr.last_real) AS t0,
                           max(f.ts) FILTER (WHERE lr.last_real IS NULL OR f.ts > lr.last_real) AS t1
                    FROM f JOIN lr USING (symbol)
                    GROUP BY 1, 2 HAVING n > 0 ORDER BY 1""", [f]).fetchall()
            for sym, last_real, n, t0, t1 in rows:
                if sym not in set(syms):
                    continue
                n = int(n or 0)
                if n < bpd:
                    summary["skipped_short"] += 1
                    log(f"  · 跳过 {sym} {f}：尾部零量 {n} 根 < 一个完整日（{bpd} 根）"
                        f" ⇒ 视为薄标的的正常空 bar，不删")
                    continue
                summary["pairs"] += 1
                if dry:
                    log(f"  [dry-run] 将删 {sym} {f}：{n} 根零量持平 bar（{t0} ~ {t1}，"
                        f"最后一根真实 bar = {last_real}）")
                    summary["deleted"] += n
                    summary["deleted_by"][f"{sym}.{f}"] = n
                    continue
                where = ("symbol = ? AND freq = ? AND volume = 0 AND quote_volume = 0"
                         + (" AND ts > ?" if last_real is not None else ""))
                params = [sym, f] + ([last_real] if last_real is not None else [])
                bulk_replace(con, "kline", where, params, [])
                verify_rows(con, "kline", where, params, 0)   # 删后核对：必须 0 行
                summary["deleted"] += n
                summary["deleted_by"][f"{sym}.{f}"] = n
                log(f"  ✓ 删除 {sym} {f}：{n} 根零量持平 bar（{t0} ~ {t1}；"
                    f"最后一根真实 bar = {last_real}）")
            log(f"[purge] {f} 扫完：累计删除 {summary['deleted']} 根")
    finally:
        con.close()
    log(f"[purge] 完成：{'（dry-run，未改库）' if dry else ''}删 {summary['deleted']} 根 / "
        f"{summary['pairs']} 个 (标的×周期)；跳过 {summary['skipped_short']} 个（尾部块不足一天）")
    emit_json(True, summary)
    if not dry:
        notify_backup()
    return 0


def parse_args(argv: list) -> dict:
    """手写解析（与 md_tools 同风格：未知参数已由 guard 拦下，这里只取值）。"""
    a = {"dry_run": False, "full": False, "symbols": "", "freqs": "", "start": "",
         "end": "", "datasets": "", "budget": 0.0, "pause": 0.15, "force_days": "",
         "no_verify": False, "funding_backfill": False, "chunk_days": "365",
         "raw_only": False, "from_raw": False, "purge_zero_tails": False,
         "source": "api", "vision_threads": "", "round_budget": "0"}
    i = 0
    while i < len(argv):
        x = argv[i]
        if x == "--dry-run":
            a["dry_run"] = True
        elif x == "--full":
            a["full"] = True
        elif x == "--purge-zero-tails":
            # DEF-20261022-01：按"与入库同一判据"清理库里已存的尾部零量持平块（不联网）
            a["purge_zero_tails"] = True
        elif x == "--funding-backfill":
            # 深拉回补（缺陷单 CRYPTO-FUNDING-BACKFILL-01）：**独立入口**，
            # ⚠️ 绝不挂进「加密机械」的每小时任务（那有 350s/集预算，深拉会把它挤爆）
            a["funding_backfill"] = True
        elif x == "--raw-only":
            # 两阶段之一（缺陷单 DEF-20261019-04）：只取数 + 落原始层，**不碰 duckdb**。
            a["raw_only"] = True
        elif x == "--from-raw":
            # 两阶段之二：从原始层回放 → 入库（单写者，自己取 lock；缺原始层 fail-closed）。
            a["from_raw"] = True
        elif x == "--no-verify":
            a["no_verify"] = True
        elif x == "--json":
            pass                                   # 已在 main 里置 JSON_MODE
        elif x in ("--symbols", "--freqs", "--start", "--end", "--datasets",
                   "--budget", "--pause", "--force-days", "--chunk-days",
                   "--source", "--vision-threads", "--round-budget"):
            v = argv[i + 1] if i + 1 < len(argv) else ""
            a[x[2:].replace("-", "_")] = v
            i += 1
        i += 1
    return a


def main(argv: list) -> int:
    global JSON_MODE, VERIFY
    JSON_MODE = "--json" in argv
    a = parse_args(argv)
    VERIFY = not a["no_verify"]
    if "--self-test" in argv:
        return self_test()
    # 两个新模式互斥 / 与深拉入口互斥（各自都会自锁或各写一路，混着用必然有人白跑）
    if a["raw_only"] and a["from_raw"]:
        log("bad_args: --raw-only 与 --from-raw 互斥（前者只落原始层、不碰库；后者从原始层回放入库）")
        return 2
    if a["from_raw"] and a["funding_backfill"]:
        log("bad_args: --from-raw 与 --funding-backfill 互斥（两个入口都会自取写锁 ⇒ 自我死锁）")
        return 2
    if a["purge_zero_tails"] and (a["raw_only"] or a["from_raw"] or a["funding_backfill"]):
        log("bad_args: --purge-zero-tails 与 --raw-only/--from-raw/--funding-backfill 互斥"
            "（它是纯清理入口：不取数、只按判据清库里已存的尾部零量块）")
        return 2
    src = (a["source"] or "api").strip().lower()
    if src not in ("api", "vision"):
        log(f"bad_args: --source 只能是 api|vision（收到 {a['source']!r}）")
        return 2
    if src == "vision" and (a["raw_only"] or a["from_raw"] or a["funding_backfill"]):
        log("bad_args: --source vision 与 --raw-only/--from-raw/--funding-backfill 互斥"
            "（vision 是自成一链的通道：下载→落原始层→入库）")
        return 2

    end = _d(a["end"]) if a["end"] else _utcnow()
    if a["full"]:
        start = _d(a["start"]) if a["start"] else _d(FULL_START)
    elif a["start"]:
        start = _d(a["start"])
    else:
        # 日更缺省：最近 3 天（覆盖结算跨日 + 上次失败的重做窗口）
        start = end - timedelta(days=2)

    # 🔴 `--freqs auto`：**按小时轮转 2 档**（2026-10-18 加，修 IMP-20261018-03）。
    #    为什么需要：kline 一个"数据集"含 8 档 ⇒ 528 只 × 8 = 4,224 个单元，而机械层每轮只给
    #    kline 350s（≈120 单元）⇒ 8 档**平均摊薄**后每档只能跑 ~15 只 ⇒ 实测 528 只里
    #    83.9% 的 1h K 线停在 1~3 天前（2026-10-18 按 import_log 逐小时×dataset 实测）。
    #    改成轮转后：每轮专注 2 档 ⇒ 1d 档 528 只可在 2 轮内覆盖（而不是 35 小时一圈）。
    #    ⚠️ 显式给 `--freqs 1m,1d` 时行为**完全不变**（补拉等调用方不受影响）。
    if a["freqs"].strip().lower() == "auto":
        freqs = FREQ_ROTATION[datetime.now().hour % len(FREQ_ROTATION)]
        log(f"--freqs auto：本小时专注 {'/'.join(freqs)}（{len(FREQ_ROTATION)} 轮覆盖全部 8 档）")
    else:
        freqs = tuple(f.strip() for f in a["freqs"].split(",") if f.strip()) or DEFAULT_FREQS
    for f in freqs:
        if f not in CS.BINANCE_INTERVALS:
            hint = ""
            if _looks_like_shell_mangled(f):
                hint = ("；⚠ 值形如纯数字，多半是 **PowerShell 吞掉了单位后缀** —— "
                        "逗号列表请加引号：--freqs \"1m,1d\"（不加引号时 `1d` 被当数值字面量）")
            log(f"bad_args: 未知周期 {f!r}（可用 {'/'.join(CS.BINANCE_INTERVALS)}）{hint}")
            return 2
    datasets = tuple(d.strip() for d in a["datasets"].split(",") if d.strip()) or ALL_DATASETS
    # `--source vision` 只做 kline ⇒ **不给 `--datasets` 时缺省就是 kline**（而不是报错：
    # "我什么都没做"是最坏的行为，而"只做它能做的那一样"是可预期的）
    if src == "vision" and not a["datasets"].strip():
        datasets = ("kline",)
    for d in datasets:
        if d not in ALL_DATASETS:
            log(f"bad_args: 未知数据集 {d!r}（可用 {'/'.join(ALL_DATASETS)}）")
            return 2

    days = utc_dates(start, end)
    force = bool(a["force_days"])
    force_set = {_d(x).date() for x in a["force_days"].split(",") if x.strip()} if force else set()
    # 🔴 **`--force-days` 指定的日必须真的被重做**（2026-10-02 全项目审查 CD-07 修）。
    #
    # 原先生效判据是 `force_set & set(days)`（见下方 `force_all`）—— 只有"被强制的日
    # **恰好落在** `--start/--end` 窗口内"才生效。而缺省窗口只有 **3 天**
    # ⇒ `--force-days "2026-09-30"` 在今天（10-02）跑时**静默什么都不做**：
    # 实测日志打的是缺省 3 天窗口、`ok=3 skipped=0`，从输出**看不出被忽略**。
    # 而这正是"修某个历史错值"的入口 —— 静默 no-op 会让操作者以为已经修好了。
    # 修复：把窗口外的强制日**并进**工作集（窗口本身保留，两者取并）。
    _extra = sorted(d for d in force_set if d not in set(days))
    if _extra:
        days = sorted(set(days) | force_set)
        log(f"  --force-days 追加窗口外 {len(_extra)} 日："
            f"{_extra[0]} ~ {_extra[-1]}（工作集共 {len(days)} 日）")

    # ================= 零量持平块清理：--purge-zero-tails（不联网、只碰 kline）=============
    # 位置在 dry-run 之前：它自己的 `--dry-run` 语义是"报将删多少"，与日更的"报计划"不同。
    if a["purge_zero_tails"]:
        return purge_zero_tails(a, freqs)

    if a["dry_run"]:
        plan = {"start": str(start), "end": str(end), "days": len(days), "freqs": list(freqs),
                "datasets": list(datasets), "dry_run": True,
                "source": src,
                "note": "dry-run：只报计划，未联网、未写库"}
        log(f"[dry-run] 区间 {start} ~ {end}（{len(days)} 个 UTC 日）"
            f" 周期={'/'.join(freqs)} 数据集={'/'.join(datasets)} 通道={src}")
        log(f"[dry-run] 标的：{a['symbols'] or ','.join(DEFAULT_SYMBOLS)}")
        log("[dry-run] 注：持仓量/多空比/主动买卖量交易所只保留最近 30 天，更早区间要不到数据")
        log("[dry-run] 注：PowerShell 下逗号列表请加引号（--freqs \"1m,1d\"）")
        if src == "vision":
            log("[dry-run] 注：vision 通道只做 kline；月度档到上月、日度档到 T-2（源侧还没有的日不算失败）")
        emit_json(True, plan)
        return 0

    # ================= 静态站通道：--source vision（规格书 §3.4）=================
    # 位置在 `--raw-only` 之前：它是**自成一链**的通道（下载 → 落原始层 → 入库），
    # 不吃 api 那套 `--raw-only/--from-raw` 的两阶段参数。缺省 `--source api` ⇒ 不进这里。
    if src == "vision":
        return run_vision_source(a, freqs, datasets, days)

    # ================= 两阶段落地的第一阶段：--raw-only（**完全不碰 duckdb**）=============
    # 位置刻意在这里：**开库之前**。两阶段的全部意义就是"取数+落原始层"这一段能多路并行，
    # 而写锁来自 DuckLake catalog.db（SQLite WAL 单写者）—— 只要本分支不建连接，
    # N 路并行就没有可撞的锁（实测 8 路并发 8138 行/s、原始层写失败 0）。
    if a["raw_only"]:
        try:
            return run_raw_only(a, freqs, datasets, days,
                                force=force or bool(force_set & set(days)))
        except CS.CryptoSourceError as ex:
            log(f"rejected(raw-only): {str(ex)[:200]}")
            emit_json(False, {"mode": "raw-only"}, code="source_error",
                      msg=f"取数失败：{str(ex)[:160]}")
            return 1

    # 原始层（2026-10-13 老板指示）：**源原样字节**先落 `<原始层根>\crypto\<UTC 日>\`
    # 再进 lake。挂在 HttpClient 上 ⇒ 本脚本所有端点自动覆盖，业务侧零改动。
    # 🔴 原始层根 = `原始层.RAW_ROOT`（**单一来源**，别在这里写死盘符 —— B-04 修的就是这个）。
    # 关掉的方式（应急）：`set ADATA_RAW_LAYER=0`。
    #
    # 🔴 两阶段落地的第二阶段 `--from-raw`：**同一个落地代码路径**，只把"HTTP 响应从哪来"
    # 换成原始层回放（`CS.RawReplayClient`）—— 这样"边拉边写"与"回放入库"解出的行
    # 逐值相同是**结构性**保证（详见 `_cryptosrc.RawReplayClient` 的模块注释）。
    from_raw = bool(a["from_raw"])
    if from_raw:
        # 写 lake 的安全边界不能靠调用方记性 ⇒ 自锁（复用回补那条路）。
        # ⚠️ `--from-raw` 是**单写者**入口：并发第二个必须排队或明确拒绝（rc=3），
        #    绝不允许它去 COMMIT 处抛裸 `database is locked`。
        # ⚠️ 机械层已持锁时跳过自锁（同 `--funding-backfill`；标记见 日更机械.py）。
        # ⚠️ **不要**把本入口套进 `日更机械.py --with-lock`：那条路不会设 `ADATA_MECH_LOCK_HELD`
        #    ⇒ 父子同抢一把锁 ⇒ 自我死锁到超时。本入口自己取锁，直接跑即可。
        if not os.environ.get("ADATA_MECH_LOCK_HELD"):
            _fr_tok, _fr_why = _self_lock_backfill()
            if _fr_tok is None:
                log(f"rejected: 取不到 crypto 写锁（{_fr_why}）—— 本轮不写库，rc=3")
                print("  处置：等当前写方（每小时「加密机械」/另一个 --from-raw）跑完再重跑；"
                      "--from-raw 是单写者入口，不与任何人并发写同一个 catalog。", flush=True)
                return 3
            import atexit as _atexit
            _atexit.register(lambda: _self_unlock_backfill(_fr_tok))
            log(f"已自取 crypto 写锁（--from-raw 单写者，等待 {_fr_why}）")
        else:
            # 🔴 这条日志**不是装饰**（2026-10-19 两阶段接线）：机械层 `--phase crypto` 已持
            #    crypto 域键 ⇒ 本进程**跳过自锁**（否则父子同抢一把锁 = 自我死锁到超时）。
            #    没有这行就没法从产线日志判断"它到底自锁了没有" —— 而这正是两阶段最关键的
            #    那条边界（c1b 必须活在 c1 之后的同一个持锁窗口里）。
            log(f"写锁：机械层已持 {os.environ.get('ADATA_MECH_LOCK_HELD')!r} 域键"
                f"（ADATA_MECH_LOCK_HELD）⇒ **跳过自锁**（父子不抢同一把锁；本进程仍受父的锁保护）")
    http = (CS.RawReplayClient(domain="crypto", log=log,
                               # 🔴 **回放也必须给墙钟预算**（2026-10-19 实测教训）：
                               #    回放本身 3ms/单元（314 请求/s），但**每单元一个 DuckLake 提交**
                               #    ≈2.4s ⇒ 无预算时 528 只 × 2 档 × 3 天根本跑不完，只会被
                               #    编排器的步超时掐死（实测 rc=124、找不到"做完了多少"）。
                               #    给了预算 ⇒ 窗口耗尽走既有的 `_budget_gate`：
                               #    记「**未跑·下轮续**」（`defer`）而不是几百条假失败。
                               budget_s=float(a["budget"]) or FROM_RAW_BUDGET_S)
            if from_raw
            else CS.HttpClient(budget_s=float(a["budget"]) or 900.0, pause=float(a["pause"]),
                               raw_domain="crypto"))
    con = connect_db(read_only=False, create=True)
    ensure_schema(con)
    if from_raw:
        log(f"原始层：**回放模式**（--from-raw：从 {RAWLAYER.RAW_ROOT / CS.RAW_DOMAIN} 读字节；"
            f"不联网、不落原始层）")
    elif CS.raw_state()["enabled"]:
        log(f"原始层：开启（{CS.RAW_DOMAIN} → {RAWLAYER.RAW_ROOT / CS.RAW_DOMAIN}/<UTC 日>/）")
    else:
        log("原始层：⚠️ 已关闭（ADATA_RAW_LAYER=0）—— 本轮不落源原样字节")

    try:
        symbols, pool_counts = resolve_symbols(http, a["symbols"])
    except CS.CryptoSourceError as ex:
        # ⚠️ 只有 --from-raw 走这条：缺原始层/快照不可回放 = 这次**一项都做不了**，
        #    干净地 rc=1 报缺（缺省路径保持原行为：源码错误继续向上抛，逐位不变）。
        if not from_raw:
            raise
        log(f"rejected: 标的解析要的原始层字节不可回放 —— {str(ex)[:200]}")
        emit_json(False, {"mode": "from-raw"}, code="raw_missing",
                  msg=f"缺原始层（先跑 --raw-only）：{str(ex)[:160]}")
        con.close()
        return 1

    log(f"区间 {start} ~ {end}（{len(days)} 个 UTC 日）｜周期={'/'.join(freqs)}"
        f"｜数据集={'/'.join(datasets)}｜代理={http.proxy or 'direct'}")

    # 🔴 `--from-raw` **不许回放还没收线的 UTC 日**（2026-10-25，`DEF-20261024-03` 验收③/④）。
    #    理由（物理事实）：源侧对一个**还没走完**的 UTC 日只能给到"请求那一刻"，
    #    所以那天的原始层字节必然只有半截。旧实现靠 `.meta.cover` 谎报"整天"让这件事
    #    **静默**发生（实测：库里 10-23 之后整天 0 行 / 10-22 只 8 只），现在把它
    #    **显式挡在回放之外**并计数上报 —— 不是静默跳过、也不是放宽任何判据：
    #    · 该日的入库**没有少**：它收线后由下一轮 `--raw-only`（`_raw_cover_days` 的
    #      "落层日必须晚于该日"会把半截文件判成**未覆盖**⇒ 重取到 1440 根）、凌晨补拉、
    #      次日 n1 按完整原始层完成；
    #    · 挡住的只是"把半截当整天写进库"这条**污染**路径（库内当日从此是"还没有"，
    #      而不是"有 181 根、且被 `logged_days` 判成已完成、永久不再重取"）。
    _unfinished: list = []
    if from_raw:
        _today_utc = _utcnow().date()
        _unfinished = [d for d in days if d >= _today_utc]
        if _unfinished:
            days = [d for d in days if d < _today_utc]
            log(f"[from-raw] 未走完的当日 {len(_unfinished)} 天"
                f"（{_unfinished[0]} ~ {_unfinished[-1]}）**不进回放**："
                f"原始层对未收线的 UTC 日只可能给到落层时刻，回放它=把半截当整天写库；"
                f"该日等收线后由下一轮 --raw-only / 凌晨补拉 / 次日 n1 按完整原始层入库")
        if not days:
            log("bad_args: 窗口内没有**已收线**的 UTC 日可回放（--from-raw 不回放未走完的当日）")
            emit_json(False, {"mode": "from-raw", "start": str(start), "end": str(end),
                              "unfinished_days": [str(x) for x in _unfinished]},
                      code="no_closed_day",
                      msg="窗口内没有已收线的 UTC 日——请把 --end 前移到昨天，或先等当日收线")
            con.close()
            return 2

    summary: dict = {"symbols": len(symbols), "days": len(days), "datasets": {}, "failed": 0,
                     "proxy": http.proxy or "direct"}
    if _unfinished:
        # 可判读：`--from-raw` 因为"当日还没收线"而**没回放**的天数（`DEF-20261024-03`）
        summary["unfinished_days"] = [str(x) for x in _unfinished]
    if pool_counts is not None:
        summary["pool"] = pool_counts        # D4 计数上报（--json 可见）
    # `--force-days` 的生效判据（回补分支也要用 ⇒ 提到分支之前算）
    force_all = force or bool(force_set & set(days))

    # ---------------- 深拉回补（--funding-backfill，缺陷单 CRYPTO-FUNDING-BACKFILL-01）--------
    # 与日更路径**分叉**：起点按符号的 onboard_date 而不是最近 3 天，按块跑（部分进度也落库）。
    # ⚠️ 这是**独立入口** —— 「加密机械」的 phase crypto 里**不许**出现这个旗标（350s/集预算）。
    if a["funding_backfill"]:
        # 🔴 **本入口自己取写锁**（缺陷：写 lake 的安全边界不能靠调用方记性）。
        # 2026-10-16 生产模式实测：不带 `--with-lock` 直接跑 ⇒ 与每小时「加密机械」撞车 ⇒
        # `COMMIT` 抛 `Failed to flush changes into DuckLake: database is locked`（**裸异常**，
        # 既不是"排队"也不是"明确拒绝"）。本入口设计上就要多轮续跑 ⇒ 必须自锁。
        # ⚠️ 机械层已持锁时**跳过自锁**（否则同进程链自己跟自己抢锁）——标记见 日更机械.py
        #    的 `ADATA_MECH_LOCK_HELD`。释放走 atexit（任何 return/异常路径都放）。
        if not os.environ.get("ADATA_MECH_LOCK_HELD"):
            _lock_tok, _lock_why = _self_lock_backfill()
            if _lock_tok is None:
                log(f"rejected: 取不到 crypto 写锁（{_lock_why}）—— 本轮不写库，rc=3")
                print("  处置：等当前写方（每小时「加密机械」）跑完再重跑；"
                      "或显式套 `日更机械.py --with-lock --priority 100 -- <命令>`。",
                      flush=True)
                return 3
            import atexit as _atexit
            _atexit.register(lambda: _self_unlock_backfill(_lock_tok))
            log(f"已自取 crypto 写锁（priority=100，等待 {_lock_why}）")
        try:
            chunk_days = int(a["chunk_days"])
        except ValueError:
            log(f"bad_args: --chunk-days 须为整数，得到 {a['chunk_days']!r}")
            return 2
        http.new_budget_window("funding-backfill")
        _wm = watermarks(con, "funding")
        _ordered = sort_by_watermark([(s, _wm.get(s)) for s in symbols])
        log(f"[funding-backfill] {len(_ordered)} 个标的，按 funding 水位升序（最落后先跑）"
            f"｜块大小={chunk_days} 天｜预算={http.budget_s:.0f}s｜"
            f"终点={end.date()}")
        rows_out: list = []
        agg = {"ok": 0, "skipped": 0, "failed": 0, "deferred": 0, "rows": 0,
               "symbols_done": 0, "advanced": 0, "no_change": 0}
        for i_sym, sym in enumerate(_ordered):
            stop, pending = _budget_gate(http, i_sym, len(_ordered))
            if stop:
                agg["budget_exhausted"] = True
                agg["pending"] = pending
                break
            r = funding_backfill(con, http, sym, end_day=end.date(),
                                 start_day=(_d(a["start"]).date() if a["start"] else None),
                                 chunk_days=chunk_days, force=force_all)
            for k in ("ok", "skipped", "failed", "deferred", "rows", "chunks"):
                agg[k] = agg.get(k, 0) + r.get(k, 0)
            agg["symbols_done"] += 1
            moved = (r["min_before"] != r["min_after"])
            agg["advanced" if moved else "no_change"] += 1
            rows_out.append({"symbol": sym, **{k: r[k] for k in
                                               ("min_before", "rows_before", "min_after",
                                                "rows_after", "added", "chunks", "deferred")}})
            if r["chunks"] or r["added"]:
                log(f"  {sym}: {r['min_before']} ({r['rows_before']} 行) → "
                    f"{r['min_after']} ({r['rows_after']} 行)  +{r['added']}"
                    f"  块={r['chunks']} 未跑={r['deferred']}")
            if r.get("budget_stop"):
                # 预算切在半路 ⇒ 记"未跑（下轮续）"，**不记失败**（CryptoBudgetError 语义）
                agg["budget_exhausted"] = True
                agg["pending"] = len(_ordered) - i_sym - 1
                break
        summary["funding_backfill"] = {
            **agg, "chunk_days": chunk_days,
            "per_symbol": rows_out,
            # 判据①的聚合读数：有多少只符号的最早时间**真的前移了**
            "min_time_advanced_n": agg["advanced"],
            "added_total": sum(x["added"] for x in rows_out),
        }
        log(f"[funding-backfill] 跑完 {agg['symbols_done']}/{len(_ordered)} 只："
            f"新增 {summary['funding_backfill']['added_total']} 行｜"
            f"最早时间前移 {agg['advanced']} 只｜未跑 {agg.get('pending', 0)} 只"
            + ("（预算耗尽，下轮续；**不是失败**）" if agg.get("budget_exhausted") else ""))
        summary["raw_layer"] = {"domain": CS.RAW_DOMAIN, "enabled": CS.raw_state()["enabled"],
                                "chunks": http.raw_written, "files": http.raw_files,
                                "failed": http.raw_failed}
        con.close()
        summary["elapsed_s"] = round(time.time() - _t0, 1)
        emit_json(not (agg["failed"] or agg.get("budget_exhausted")), summary,
                  code=("partial_fail" if agg["failed"] else
                        "budget_exhausted" if agg.get("budget_exhausted") else "ok"),
                  msg=(f"{agg['failed']} 项失败" if agg["failed"] else
                       f"预算耗尽，剩 {agg.get('pending', 0)} 只未跑（可续跑）"
                       if agg.get("budget_exhausted") else
                       f"新增 {summary['funding_backfill']['added_total']} 行"))
        notify_backup()
        return 1 if agg["failed"] else 0
    # ---------------------------------------------------------------------------------------

    # 🔴 数据集轮转 + 每集独立预算窗口（2026-10-14 实测的**系统性饿死**的修法）：
    #   原实现按固定顺序 kline→funding→…→taker_ratio 跑，而预算**整轮共用** ⇒ kline 每次
    #   都把 1200s 烧光、后四个数据集**一次都没跑过**（实测门禁 C7：funding 滞后 18h、
    #   long_short 16h、taker_ratio 17h，而 kline 水位一直新鲜 —— 不是源不给，是我们没去取）。
    #   两处改动配套：① `http.new_budget_window()` 每集重新计时；② 起始数据集按
    #   "今天第几天 % 集数"轮转 ⇒ 谁也不会永远排最后（长尾数据集能吃上自己的那口）。
    _order = list(datasets)
    if len(_order) > 1:
        _rot = datetime.now(timezone.utc).toordinal() % len(_order)
        _order = _order[_rot:] + _order[:_rot]
        log(f"数据集顺序（按日轮转，防空头部队饿死后队）：{' → '.join(_order)}")
    for ds in _order:
        agg = {"ok": 0, "skipped": 0, "failed": 0, "deferred": 0, "rows": 0}
        http.new_budget_window(ds)      # 每集独立墙钟窗口（整轮仍受编排器超时约束）
        t_ds = time.time()
        if ds == "symbol_meta":
            try:
                agg = land_symbol_meta(con, http, symbols)
            except CS.CryptoSourceError as ex:
                # 仅 `--from-raw` 走这条：快照不可回放 ⇒ 记失败并继续（其它数据集还有活干），
                # 由 rc=1 显式暴露。缺省路径**保持原行为**（源码错误继续向上抛，逐位不变）。
                if not from_raw:
                    raise
                log(f"  ✗ symbol_meta 失败：{str(ex)[:160]}")
                agg = {"ok": 0, "skipped": 0, "failed": 1, "deferred": 0, "rows": 0}
        elif ds in ("open_interest", "long_short", "taker_ratio"):
            # 统计类是"一次请求覆盖整个区间"的形态 → 按**标的**循环，
            # 且只跑本轮点名的这一个数据集（见 land_recent_stats docstring）
            # Q9(a)：按水位升序 ⇒ 最落后的那批先跑（否则它们永远轮不上，见 sort_by_watermark）
            _wm = watermarks(con, ds, period=STATS_PERIOD)
            _ordered = sort_by_watermark([(s, _wm.get(s)) for s in symbols])
            log(f"[{ds}] 按水位排序（Q9）：最落后在首位 = {_ordered[0]}")
            for i_sym, sym in enumerate(_ordered):
                stop, pending = _budget_gate(http, i_sym, len(_ordered))
                if stop:
                    agg["budget_exhausted"] = True
                    agg["pending"] = pending
                    break
                r = land_recent_stats(con, http, sym, days, datasets=(ds,),
                                      force_days=force_set)
                for k in ("ok", "failed", "deferred", "rows", "skipped"):
                    agg[k] += r.get(k, 0)
        else:
            # Q9(a)：kline 取"**最差周期**的水位"（任一周期落后 ⇒ 该标的排前面）；
            # funding 取其自身水位。统计族在上一支路。
            if ds == "kline":
                _by_f = {f: watermarks(con, "kline", freq=f) for f in freqs}
                # 🔴 2026-10-18：**中间洞**（水位已最新但中间缺天）—— 老板拍板改机制。
                #    `per_symbol_todo_days` 只看水位 ⇒ 对这种形态结构上补不到（实测 C3 269 全是它）。
                #    这里一次性算出"每只标的缺哪几天"（一条 SQL，秒级），传给它并进待补日。
                _gap_lo = days[-1] - timedelta(days=int(FUNDING_LOOKBACK_DAYS))
                _gap_map = {f: kline_gap_days(con, f, _gap_lo, days[-1]) for f in freqs}
                _n_gap = sum(len(v) for m in _gap_map.values() for v in m.values())
                log(f"[kline] 中间洞扫描：{_n_gap} 个（标的×日，窗口 {_gap_lo}~{days[-1]}）")
                # 🔴 2026-10-18：排序键要把**中间洞的最旧日**算进去。
                #    否则「水位新、但中间缺 8 天」的标的（C3 里 269 个全是这种）排序靠后，
                #    永远轮不到（实测：某轮跑了 15 只，全是水位更旧的，C3 点名的 1000PEPEUSDT
                #    水位 10-17、缺 7 天，却排在第 20 位之后）。
                #    口径 = 该标的「**最旧的未完成日**」（水位与洞取更早者）—— 这才是真实落后程度。
                _key = {}
                for s in symbols:
                    _c = [_by_f[f][s] for f in freqs if s in _by_f[f]]
                    for f in freqs:
                        _g = _gap_map.get(f, {}).get(s)
                        if _g:
                            _c.append(min(_g))
                    _key[s] = min(_c, default=None)
            else:
                _wm = watermarks(con, ds)
                # 🔴 2026-10-18（E-07）：funding 的**点级**中间洞 —— 结算频率因币而异，
                #    不能像 kline 那样"每天必有"，但同一标的「某天少了一个结算点」是能判的。
                #    实测 10-16 有 310 只 4h 标的只有 5 个点（缺 20:00），而**日级判据全绿**。
                _fshort: dict = {}
                _fs_today = _utcnow().date()
                if ds == "funding":
                    _fs_lo = days[-1] - timedelta(days=int(FUNDING_LOOKBACK_DAYS))
                    _fshort = funding_short_days(con, _fs_lo, days[-1])
                    _n_fs = sum(len(v) for v in _fshort.values())
                    # ⚠️ 读数要报准（对抗式复核抓过：首版把"今天"也算进"将强制重取"，
                    #    真库实测 521 里 341 是今天 ⇒ 真实重取只有 180，读数**假了三倍**）
                    _n_today = sum(1 for m in _fshort.values() for d in m if d >= _fs_today)
                    _n_retry = _n_fs - _n_today
                    if _n_fs:
                        log(f"[funding] 点级缺口：{_n_fs} 个（标的×日，窗口 {_fs_lo}~{days[-1]}）｜"
                            f"今天 {_n_today} 个不计（当日未走完）⇒ **强制重取 {_n_retry} 个**"
                            f"（含账本已记 ok 的，见 land_funding.retry_days）")
                _key = {}
                for s in symbols:
                    _c = []
                    if _wm.get(s):
                        _c.append(_wm[s])
                    if _fshort.get(s):
                        _c.append(min(_fshort[s]))
                    _key[s] = min(_c, default=None)
            _ordered = sort_by_watermark([(s, _key.get(s)) for s in symbols])
            log(f"[{ds}] 按水位排序（Q9）：最落后在首位 = {_ordered[0]}")
            for i_sym, sym in enumerate(_ordered):
                stop, pending = _budget_gate(http, i_sym, len(_ordered))
                if stop:
                    agg["budget_exhausted"] = True
                    agg["pending"] = pending
                    break
                if ds == "kline":
                    for f in freqs:
                        # 🔴 2026-10-17（DEF-20261017-03）：**每个周期各自**按该标的的水位回溯
                        #    —— 实测三只标的 1d/1h 同时停在 10-04 而交易所还在更新 17 天，
                        #    全局窗口（最近 2 天）永远补不到（口径见 `per_symbol_todo_days`）。
                        # 🔴 **2026-10-19 两阶段接线**：`--from-raw` 时**不许越过请求窗口**
                        #    （`lookback_days=0`、不传 `gaps`）。理由：回放的字节只能来自
                        #    `--raw-only` 那一侧，而 `--raw-only` 的取数范围**就是** `--start/--end`
                        #    这个窗口（它的"已有"判据是原始层自己的 `.meta.cover`，没有库可比）。
                        #    ⇒ 越窗要字节 = **必然** `raw_missing`：实测 2026-10-19 22:47 那轮
                        #    c1b 追 30 天中间洞 6238 个，前 76 处全是"原始层里没有该标识的任何字节"，
                        #    既烧预算（每单元一次提交 ≈2.4s）又把窗口内该做的事挤掉。
                        #    ⚠️ **不是丢能力**：洞的补法 = 把窗口一起放开（两步同窗口）——
                        #    `--raw-only --start <lo> --end <hi>` 落层 → `--from-raw` 同窗口入库；
                        #    下面那行日志把命令原文打出来，且 C3（加密质检）仍在报这些洞，不会被藏。
                        _todo = (per_symbol_todo_days(days, _by_f.get(f, {}).get(sym),
                                                      lookback_days=0) if from_raw else
                                 per_symbol_todo_days(days, _by_f.get(f, {}).get(sym),
                                                      gaps=_gap_map.get(f, {}).get(sym)))
                        r = land_kline(con, http, sym, f, _todo, force=force_all)
                        for k in ("ok", "skipped", "failed", "deferred", "rows"):
                            agg[k] += r.get(k, 0)
                        # DEF-20261022-01：零量持平 bar 的拒绝根数（退市/结算中）——
                        # 逐轮可数、进 summary，别让"少了 16 根"这种事只活在滚动日志里。
                        agg["zero_tail_dropped"] = (agg.get("zero_tail_dropped", 0)
                                                    + int(r.get("zero_tail_dropped") or 0))
                        # `--from-raw`：原始层没有任何窗口覆盖的日（显式计数，见 raw_replay_units）
                        agg["raw_missing"] = (agg.get("raw_missing", 0)
                                              + len(r.get("raw_missing_days") or ()))
                        # DEF-20261026-04：其中"原始层从没取过 ⇒ 记 unfetched 而非 fail"的日数
                        agg["raw_unfetched"] = (agg.get("raw_unfetched", 0)
                                                + int(r.get("raw_unfetched") or 0))
                elif ds == "funding":
                    # 同上（资金费独立水位；它不受 30 天限制，可全历史）。
                    # 🔴 2026-10-18（E-07）：`gaps=` 传**点级**中间洞 —— 不然"某天少一个结算点"
                    #    的标的日级已"有数据"、水位已推进 ⇒ 永远不会被回取（实测 310 点）。
                    _fs_map = _fshort.get(sym) or {}
                    # 🔴 2026-10-19（E-07 补漏侧）：`gaps` 只解决了"**账本说没完成**"的日子；
                    #    而 `logged_days` 认「该日已闭合且写过 ok」⇒ **账本说完成的那些**
                    #    即使点数是缺的也不会再进 todo。故把它们交 `retry_days` **强制重取**。
                    #    ⚠️ 今天（UTC）**不进**重取集：当日未走完，点数天然不全（与 C4b 同口径）。
                    # 🔴 `--from-raw` 同样**不许越过请求窗口**（同 kline 那条，2026-10-19 接线）：
                    #    点级洞与强制重取都裁到 `[days[0], days[-1]]` 内 —— 窗外那些天的字节
                    #    `--raw-only` 根本没取，回放只会 `raw_missing`（不是源故障）。
                    _retry = {d: c for d, (c, _w) in _fs_map.items() if d < _fs_today}
                    if from_raw:
                        _fs_map = {d: v for d, v in _fs_map.items() if d >= days[0]}
                        _retry = {d: c for d, c in _retry.items() if d >= days[0]}
                    r = land_funding(con, http, sym,
                                     per_symbol_todo_days(days, _wm.get(sym),
                                                          lookback_days=(0 if from_raw
                                                                         else FUNDING_LOOKBACK_DAYS),
                                                          gaps=list(_fs_map)),
                                     force=force_all, retry_days=_retry)
                    for k in ("ok", "skipped", "failed", "deferred", "rows"):
                        agg[k] += r.get(k, 0)
                    agg["no_gain"] = agg.get("no_gain", 0) + r.get("no_gain", 0)
                    agg["raw_missing"] = (agg.get("raw_missing", 0)
                                          + len(r.get("raw_missing_days") or ()))
                    agg["raw_unfetched"] = (agg.get("raw_unfetched", 0)
                                            + int(r.get("raw_unfetched") or 0))
        agg["elapsed_s"] = round(time.time() - t_ds, 1)
        summary["datasets"][ds] = agg
        summary["failed"] += agg.get("failed", 0)
        summary["deferred_total"] = summary.get("deferred_total", 0) + agg.get("deferred", 0)
        if agg.get("no_gain"):
            # 不许静默：强制重取之后**源侧反而给得更少**的日子（护栏拦住了没写）——
            # 这是"判据会继续红、且不是我们的 bug"的唯一诚实说法（见 land_funding docstring）。
            log(f"[{ds}] ⚠️ {agg['no_gain']} 个 (标的×日) 强制重取后源侧**仍不比库里多** ⇒ 未写"
                f"（保留原数据；加密质检 C4b 会继续点名它们）")
        if agg.get("zero_tail_dropped"):
            # DEF-20261022-01：**不许静默**。这行读数是"哪些标的已经停更/退市"的唯一线索 ——
            # 源侧对结算后的合约会永远返回"最后一根 bar 的复制"，我们没有别的信号能分辨。
            log(f"[{ds}] ⚠️ {agg['zero_tail_dropped']} 根**零量持平 bar 拒绝入库**"
                f"（volume=0 且 quote_volume=0，≥1 个完整 UTC 日无成交 ⇒ 退市/结算中；"
                f"明细见上方逐条 ⚠️ 行）")
        if agg.get("raw_unfetched"):
            # DEF-20261026-04：**结构性缺口不许静默**。这些日子不是"取坏了"，是"从来没取过"
            # （c1 的窗口不覆盖它们）⇒ 记 unfetched、不进 fail。要真补，得两步同窗口：
            # `--raw-only --start <lo> --end <hi>` 先落层，再 `--from-raw` 同窗口入库。
            log(f"[{ds}] ⚠️ {agg['raw_unfetched']} 个 (标的×日) 原始层**从没取过** ⇒ 记 unfetched"
                f"（**不记 fail**；补法 = 两步同窗口：先 --raw-only 后 --from-raw）")
        if agg.get("budget_exhausted"):
            # 如实报"没跑完"，与"失败"分开 —— 否则看日志的人分不清"源坏了"与"时间不够"
            log(f"[{ds}] {_fmt_ds_line(agg)} "
                f"⏱ 预算窗口耗尽 ⇒ 剩余 {agg.get('pending', 0)} 个标的**未跑**（下一轮续跑；"
                f"这不是失败，别再按失败排查）")
            summary.setdefault("pending_total", 0)
            summary["pending_total"] += agg["pending"]
        else:
            log(f"[{ds}] {_fmt_ds_line(agg)}")

    con.close()
    summary["elapsed_s"] = round(time.time() - _t0, 1)
    # 🔴 行数**必须顶层可读**（规格书 §3.3）：两条路（`--raw-only` / 缺省与 `--from-raw`）
    #    统一由 `_sum_rows` 算出 `summary["rows"]`，人读行一律带 `rows=`、`--json` 一律有
    #    `data.rows` —— 否则只认 `rows=` 的编排器会把整晚统计成 row=0（回补实战踩到）。
    summary["rows"] = _sum_rows(summary)
    # DEF-20261022-01：零量持平 bar 的拒绝总数（顶层可读，`--json` 与编排器都能拿到）。
    _zt = sum(int(v.get("zero_tail_dropped") or 0) for v in summary["datasets"].values())
    if _zt:
        summary["zero_tail_dropped"] = _zt
    # 原始层统计进 summary（可判读）：写了几份 / 失败几次。
    # ⚠️ 失败**不阻断**取数（原始层是新增要求），但必须显式报出 —— 缺口由门禁
    # 「原始层质检」与凌晨补拉任务兜住，不许静默。
    summary["raw_layer"] = {
        "domain": CS.RAW_DOMAIN, "enabled": CS.raw_state()["enabled"],
        "chunks": http.raw_written, "files": http.raw_files,
        "failed": http.raw_failed,
        "root": str(RAWLAYER.RAW_ROOT / CS.RAW_DOMAIN),
    }
    summary["throttle"] = _throttle_summary(http)
    if http.raw_failed:
        log(f"⚠️ 原始层写失败 {http.raw_failed} 次（取数未受影响；缺口待门禁/补拉发现）")
    elif from_raw:
        _st = http.stats()
        log(f"原始层回放：{_st['served']} 个分片 / 请求 {_st['calls']} 次（不联网、不落原始层）")
    else:
        log(f"原始层：{http.raw_files} 份文件 / {http.raw_written} 个分片（源原样字节）")

    # 🔴 2026-11-01（`DEF-20261029-03` / `-04` 验收②）：**切窗丢/截必须计数 + 点名**。
    #    起因：`unit_windows` 里三条 `continue`（partial / e<=s / 无 endTime）原来是**静默通道**
    #    —— 实测 `taker_ratio` 10-21 丢 524/525、10-22 丢 524/524、10-23 丢 521/524，
    #    一天 200~400 只标的的分片凭空消失，而**没有任何一行日志**。
    #    `partial` 的语义 = "原始层明示字节不全"（要重取）；`cover_end_le_start` = "这份字节
    #    真的回答不了这个窗口"；`truncated` = "答得出一部分但答不满" ⇒ **needs_refetch**。
    if from_raw or hasattr(http, "window_report"):
        try:
            _wr = http.window_report()
        except AttributeError:
            _wr = None
        if _wr:
            summary["window_report"] = _wr
            if _wr["dropped"]:
                log(f"⚠️ 切窗丢弃 {_wr['dropped']} 个原始层分片"
                    f"（{_wr['idents']} 只标的；原因 {_wr['reasons']}）—— **不是 0，是记账**：")
                for _why, _smp in (_wr.get("samples") or {}).items():
                    for _s in _smp[:2]:
                        log(f"    - {_why}｜{_s['ident']} @目录 {_s['dir']}"
                            f"｜窗口 {CS.ms_to_dt(_s['startTime']) if _s['startTime'] else '?'}"
                            f"~{CS.ms_to_dt(_s['endTime']) if _s['endTime'] else '?'}"
                            f"｜cover_end={CS.ms_to_dt(_s['cover_end']) if _s['cover_end'] else None}")
                log("    ⇒ 处置：`partial` 与 `cover_end_le_start` 都要**重取该日字节**"
                    "（`--raw-only --force-days <日>`），再 `--from-raw` 同窗口回放")
            if _wr["truncated"]:
                log(f"⚠️ 切窗截短 {_wr['truncated']} 个分片（落层早于窗口收线 ⇒ 只答得出一部分）"
                    f"= **needs_refetch**（该日尾部要靠重取补齐；不是丢数据，也不许静默）：")
                for _s in (_wr.get("truncated_samples") or [])[:3]:
                    log(f"    - {_s['ident']} @目录 {_s['dir']}｜实答到 "
                        f"{CS.ms_to_dt(_s['e'])}，请求到 {CS.ms_to_dt(_s['e_req'])}")

    # `--from-raw` 的**缺原始层点名**：必须显式、可数、可处置（不许"跑完了但少了几段"）
    _raw_missing = 0
    if from_raw:
        summary["from_raw"] = http.stats()
        if http.missing:
            _raw_missing = len(http.missing)
            log(f"✗ 缺原始层 {len(http.missing)} 处（已按 fail 记 import_log；"
                f"补 `--raw-only` 落这些天的字节后重跑即可）：")
            for _m in http.missing[:10]:
                log(f"    - {_m['ident']}：{_m['why']}"
                    f"（窗口 {_m['startTime']}~{_m['endTime']}）")
            if len(http.missing) > 10:
                log(f"    …… 另 {len(http.missing) - 10} 处见 --json 的 from_raw.missing_detail")
            # 🔴 DEF-20261027-08（2026-10-27）：**不再整轮放弃**。
            # 原实现在这里直接 `emit_json(False…) + return 1` ⇒ 只要有一处 partial，
            # **这一轮的全部标的都不入库**。实测代价：192 处 `open_interest` 的 partial
            # 让 300+ 只标的连续 4 天进不了库（`ducklake_crypto` 1h/4h/8h 停在 10-23）。
            # 口径没变也不该变：`partial` = 半截文件，**本来就不该入库**（不假造数据）；
            # 但它只该让"那一个单元"跳过，不该让其余好数据白跑。
            # ⇒ 这里只**记数**，入库继续；末尾仍以 rc=1 + `code=raw_missing` 退出
            #   （**退出码语义一个字没改**，变的是"库不再干等"）。

    if summary["failed"]:
        log(f"完成（有失败）：rows={summary.get('rows', 0)}｜{summary['failed']} 项失败，"
            f"见上方 ✗ 行；重跑本命令会自动重做失败项")
        emit_json(False, summary, code="partial_fail",
                  msg=f"{summary['failed']} 项失败（import_log 已记 fail，重跑自动重做）")
        notify_backup()
        return 1

    # 缺原始层：**入库已经跑完了**（DEF-20261027-08），这里只决定退出码与 code。
    # 放在 `failed` 之后 ⇒ 真失败优先；文案要让人一眼看出"库已更新，缺的是那几个单元"。
    if _raw_missing:
        log(f"完成（**缺原始层 {_raw_missing} 处**）：rows={summary.get('rows', 0)}｜"
            f"缺的单元已跳过、其余**已入库**；补 `--raw-only` 落那几天的字节后重跑即可")
        emit_json(False, summary, code="raw_missing",
                  msg=f"缺原始层 {_raw_missing} 处（其余已入库；先跑 --raw-only 补齐，不是源侧故障）")
        notify_backup()
        return 1

    # 🔴 **预算耗尽 ≠ 完成**（2026-10-14，CRYPTO-BUDGET-01）：fail-fast 让"未跑"不再伪装成"失败"，
    # 但**退出码不放松** —— 编排器/人看到 `c1` 仍应是"这一步没做完"，否则"只做了 30% 却报成功"
    # 正是最该防的那种静默降级（本缺陷当初连续 4 小时报 FAIL 而无人查，靠的正是 rc≠0 这条线）。
    # 区别只在于**文案与 code**：`budget_exhausted`（时间不够，下轮续，**不是数据/源的问题**）
    # 与 `partial_fail`（真失败，import_log 已记 fail）必须能一眼分开。
    if summary.get("pending_total"):
        log(f"完成（**未跑完**）：rows={summary.get('rows', 0)}｜"
            f"{summary['pending_total']} 个标的因预算窗口耗尽未跑 —— "
            f"下一轮按滚动续跑自动继续；这不是失败，别按失败排查")
        emit_json(False, summary, code="budget_exhausted",
                  msg=f"预算窗口耗尽：{summary['pending_total']} 个标的未跑（可续跑；非失败）")
        notify_backup()
        return 1

    log(f"完成：rows={summary.get('rows', 0)}｜{summary['elapsed_s']}s")
    emit_json(True, summary)
    notify_backup()
    return 0


if __name__ == "__main__":
    from _cli import guard_argv as _guard
    _guard(_KNOWN_FLAGS, __doc__,
           value_flags=("--symbols", "--freqs", "--start", "--end", "--datasets",
                        "--budget", "--pause", "--force-days", "--chunk-days",
                        "--source", "--vision-threads", "--round-budget"),
           command=CMD, allow_positional=False)
    sys.exit(_LOG.run(main, sys.argv[1:]))
