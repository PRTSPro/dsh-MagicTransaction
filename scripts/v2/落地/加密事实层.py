# -*- coding: utf-8 -*-
r"""加密事实层（`fact\crypto`）—— 落地 / 校验 / 断点续跑（2026-10-28，P1+P2）
================================================================================

🔴 **写代码纪律（2026-10-30 血的教训，第 ㉓ 种形态）**
    **`except` 里不许只 `pass`。** 本脚本第一版把 `source_window_expired` 的判据写成
    `_dt.date.today()` —— 而模块级根本没有 `_dt` 这个别名 ⇒ 抛 `NameError` ⇒ 被
    `except Exception: pass` **静默吞掉** ⇒ 5,858 条一个都没生成，而：
      · 程序**没崩**（没人会去查）；· **QC 仍然 PASS**（"没生成"和"生成 0 条"看起来一样）；
      · **只有拿预期数去对**才会发现。
    ⇒ 要么记日志、要么让它响。这是**代码级的"作业静默死"**，与 ⑩ 同族。

本脚本是「加密业务层重建」的 **P1（事实层规范）+ P2（事实层填充）** 唯一载体。
计划正本：`工作区\加密业务层重建_20261028\方案_20261028.md` §5（P1/P2）。
证据包：`工作区\加密水位_20261028\加密数据水位报告_20261028.md`。

## 为什么要有事实层（别把它当"多存一层"）
加密业务层的病是**事务粒度**：每 (标的×档×天) 一个独立小事务（45,772 个 0.87MB 碎片 /
catalog 68MB / 单次带谓词查询 ~0.5s / 单单元入库 2.2s）。事实层把「解析 + 清洗 + 事务聚合」
提前到 **天×档一个 parquet**，业务层（v2）从此**一天×一档 = 一个事务**；同时它是
「业务层可从原始层+事实层重建」这条设计的**唯一承接点**。

## 目录契约（P1.1；**改一次 = 一次数据迁移，别动**）
    <FACT_ROOT>\crypto\kline\<freq>\<YYYY-MM>\<YYYY-MM-DD>.parquet    ← kline 带 freq
    <FACT_ROOT>\crypto\<dataset>\<YYYY-MM>\<YYYY-MM-DD>.parquet       ← 其余 5 个不带
    ...\<YYYY-MM>\<YYYY-MM-DD>_meta.json                            ← 与日文件**同目录**
    <FACT_ROOT>\crypto\_state\source_conflicts.json                  ← raw↔旧库差异逐条点名
    <FACT_ROOT> = `路径.FACT_ROOT`（现 D:\A-data\fact；**不在本文件写盘符**）
    `<freq>` ∈ 1m/5m/15m/30m/1h/4h/8h/1d（8 档，正本 `加密日更.DEFAULT_FREQS`）；`<dataset>` ∈ 6 个（见 `DATASETS`）

🔴 **`_meta.json` 不能都叫 `_meta.json`**：一个月目录放 ~30 天，同名会互相覆盖
⇒ 固定为 `<日期>_meta.json`。这是本契约里唯一与方案字面不同的地方，理由：方案要的是
"一天一份对应元数据"，不是那个文件名。

## 列契约（P1.2）：与业务层**逐列同名同型**，不许改名/换序
    kline 13 / funding 5 / open_interest 6 / long_short 8 / **taker_ratio 7**（方案写的 6 是错的）
     / metrics_5m 10（旧库 `DESCRIBE` 实测；2026-10-28 按 Lead 要求纳入）
一个日文件 = 该 (dataset[,freq]) **当天全市场所有标的**（`long_short` 含三种 kind、
`period` 一律 `1h`；`metrics_5m` 的 `period` 一律 `5m`）。判据侧 `加密事实层质检.py` 直接拿业务层 `DESCRIBE` 逐列对拍。

## `_meta.json` 契约（P1.3；8 个键，缺一即判红）
    {source_kind: raw|lake_baseline, source_detail, cover{start,end}, rows, sha256,
     generated_at, rebuildable, tool_version}

🔴 **`rebuildable` 是判据字段，不是注释**：
    * `source_kind == "raw"` ⇒ `rebuildable == True`（从原始层清洗出来，能重算）；
    * `source_kind == "lake_baseline"` ⇒ `rebuildable == False`（**从旧业务层导出的基线**，
      **物理上无法复算**：没有可重放的原始字节）。
    两者不一致 = "把基线说成可重建"（方案 §6 债 7）⇒ 质检 F1 直接判红。

## 清洗规则（P1.4）：**复用 `落地\加密日更.py` 的现有实现，不新造第二套**
    * 取数/解析：`_cryptosrc.binance_klines|funding|open_interest|long_short|taker`；
    * 请求形状：`加密日更._fetch_kline / _fetch_funding / _fetch_stats`（**同一处**，防漂移）；
    * 尾部零量持平 bar：`加密日更.trim_trailing_zero_bars`（DEF-20261022-01 的口径与阈值）；
    * `funding.mark_price` 无效值口径 = `_cryptosrc.parse_funding`（`markPrice` 缺失 ⇒ `0.0`），
      与日更 REST 路径逐位一致；归档通道那套 `NULL` 口径**不在这里**（见「已知边界 2」）；
    * 时区：一律 **UTC naive**（`_cryptosrc.ms_to_dt`）。

## 原子写 / 幂等 / 断点续跑（P1.5 / P2.D）
    * 落盘：同目录 `<name>.parquet.tmp` → `os.replace`（失败不覆盖旧文件）；`_meta` 同法；
    * 幂等：默认跳过已存在且 meta 键齐的单元（重跑不重复、不丢）；`--date` 强制重做；
    * 断点：`_state\加密事实层进度.json`（逐单元 rows/sha/source_kind/at）；
      跑的时候另写 `.填充中` 心跳标记 ⇒ 判据能把"填到一半"与"填坏了"分开（60 分钟衰减）。

## 两个来源（P2.A / P2.B）
    * `--from-lake`：只读旧库按 (天×档) 导出 ⇒ `lake_baseline` / `rebuildable=false`。
      实现是"(数据集×档×月) 一次查询 + `PARTITION_BY(_day)`"再逐日落位 —— 逐日一查实测
      1.4s/单元（22,933 单元 ≈ 9 小时），按月批量把 DuckLake 每查一次都要过 45,772 条
      文件元数据那笔固定成本摊掉 ⇒ 实测降到 1 小时量级（见 `_export_month_partitioned`）。
    * `--from-raw`：原始层 → 复用日更链的解析/清洗/窗口 ⇒ `raw` / `rebuildable=true`。
      实测：`1000FLOKIUSDT.klines.5m` 的 2023 年宽段文件（46 分片）回放出 68,922 行 /
      240 天，与旧库逐日 count **逐值相等（Δ=0）**。

## ⚠️ 「两边都有该以谁为准」—— 本脚本口径（比方案字面**更保守**，Lead 请复核）
方案 §5 P2.C 写"以 raw 为准"。但实测 raw 的 REST 链**不是**全市场覆盖（例：2023 年 5m 的
REST 窗口只覆盖当时已上市的标的；库内 2023 年 5m 是 `加密归档源` 从归档 CSV 灌的）
⇒ 对这些日**照字面"以 raw 为准" = 每天丢一批标的**，与 AGENTS 硬约束"不许用更少的数据
覆盖更多"（DEF-20261022-01 的既有口径）直接冲突。本脚本默认（**数据安全优先**）：
    · raw 行数 **>=** 旧库该单元行数 ⇒ 写 raw 版（`rebuildable=true`），差异记 `raw_fuller`；
    · raw 行数 **<**  旧库该单元行数（库里有基线）⇒ **保留基线**（`rebuildable=false`），
      差异记 `raw_short` 并写明"raw 侧结构不全"——**绝不静默丢行**；
    · 旧库没有、raw 有 ⇒ 写 raw 版，记 `raw_only`（这正是"库里漏入库"的可数证据）。
要按方案字面执行：加 `--raw-wins-always`（此时 `raw_short` 也写 raw 版并逐条点名）。

## 已知边界（**显式登记，不静默跳过**）
1. **`metrics_5m` 已纳入（2026-10-28 Lead 要求）但只走基线**：旧库 1,463,188 行
   （2026-10-12~10-25）按 `lake_baseline` 导出，`rebuildable=false` —— 因为 raw 侧只有
   `加密归档源.py` 的**归档 CSV 通道**（`SYM.metrics`），那是边界 2 明令不进本层的第二套清洗。
   要把这 14 天升级成"可重建"，必须在 `加密归档源.py` 与事实层之间**共用一份解析实现**
   （不是本层再加一套），属 P2/P3 决策项，已登记在交付报告「未验证项」。
2. **原始层的归档 CSV 通道不在本层口径内**：raw 里 `*.klines.<freq>.csv` / `*.fundingRate` /
   `*.markPriceKlines` / `*.metrics` 属 `加密归档源.py` 的另一条清洗路径（月/年包直接进库）。
   本层只承接 **REST 链**（`_fetch_*` 那条），否则就是"第二套清洗"⇒ 这些日子的事实层只有
   `lake_baseline`（`rebuildable=false`），并在 `source_detail` 点名。
3. **`symbol_meta` / `import_log` 不是事实层数据集**（注册表/账本，不是"天×档"数据）。
4. **行序与字节可复算性的准确边界（2026-10-28 实测，别写过头）**：
   文件内行序恒为 `symbol,<ts>` 升序（`ORDER BY` 保证；实测 2023-06-15 5m：38,304 行、
   (symbol,ts) 唯一键 38,304、破坏升序 0 行）。**同一条导出路径重跑 ⇒ 字节一致**
   （实测 `--date` 重跑两次 sha 相同）。**不同导出路径之间字节可不同**
   （月度 `PARTITION_BY(_day)` vs 逐日直写实测 sha 不同、行数与行内容一致）⇒
   判据比的是 `rows` 与"文件字节 sha256 自洽"（F4），**不比"两次生成 sha 相同"**。
5. **raw 侧 `partial` 分片的日子不进期望集合**（落层时当日未收线，物理上给不出整天）：
   在期望清单里单列 `partial_days`，判据记 WARN 点名，等 c1 补齐后 `--date` 重做。

## ⚠️ 已知坑（本轮**实测踩到过**，写死防复发）
1. **`datetime.isoformat()` 带 `T`，`_cryptosrc.dt_to_ms` 不认**：`isoformat()` 给
   `2025-09-17T15:45:00`，而 `dt_to_ms(str)` 只按 `%Y-%m-%d %H:%M:%S` 解析 ⇒ 2026-10-28
   统计族一进来就 `ValueError: time data '2025-09-17T15:45:00' does not match format`，
   **整轮 long_short 打崩**。凡把 `datetime` 变字符串喂给 `_cryptosrc` 的地方**一律 `strftime`**。
   自检项 = `--self-test` 的「onboard 时间必须走空格格式」。
2. **`1M` 与 `1m` 在 Windows 上是同一个目录**：`_cryptosrc.BINANCE_INTERVALS` 有 15 档（含 `1M`），
   拿它当 freq 白名单 ⇒ `--verify` 把 `kline/1m` 扫两遍（单元数 22,949 → 25,441，实测）。
   `FREQS` 必须写死 8 档，且 F1c 做「判据↔落地↔产线 `加密日更.DEFAULT_FREQS`」三方对拍。
3. **只读 lake 上裸 `CREATE TABLE` 会落到只读库**：挂载后 `USE crypto`，裸 `CREATE` 报
   `Cannot execute statement of type "CREATE" on database "crypto" which is attached in
   read-only mode` ⇒ 暂存表必须落**独立连接**（见 `connect_stage`）。
4. **请求窗口要用"单元窗口 ∩ 我真正要的天"**：照单元整窗请求时统计族的覆盖性断言会拿更早的
   下界去比，而载荷最早只到某天 ⇒ 52 条「分页**未覆盖**窗口起点」假失败（实测）。这些**真·不可答**
   的日子归类为 `raw_unservable`（源侧 30 天墙），不当 fail。
5. **账本会与 `_meta` 打架**：口径/载荷变化后同一单元可能从 `raw_short` 变成"无差异"，
   旧条目不清就留下"账本说保留基线、事实层却是 raw"。两条防线：`_purge_stale` 自愈 **+**
   `--verify` 的 **V7** 逐条点名（清理**不能代替**可复现的红）。

## 上界预筛（允许跳过的**充分条件**，不是估计）
跳过某 (dataset,freq,day) 的唯一合法条件是：
    `覆盖该日的 ident 数 × 该档一天的物理最大行数 < 旧库该日行数`
（kline: `加密日更.bars_per_day(freq)`；funding: 24；统计族 period=1h: 24 —— **只许取物理最大**）
⇒ 即使全部标的都满额也追不上库 ⇒ 该日**必然**落进"保留基线"，解析它没有任何信息增益。
跳过时**账本必须记一条 `raw_short`**（`raw_rows=null` + detail 写明 `上界预判` 与两个数），
并由 QC **F5** / `--verify` **V7** 复现点名 —— **不许静默跳过**。
把上界调小（收紧）就会跳过"本来能赢"的日子 ⇒ 禁止。

## 用法
    %PY% scripts\v2\落地\加密事实层.py --plan                     # 定版期望清单（F2 的期望集合）
    %PY% scripts\v2\落地\加密事实层.py --from-lake --dry-run       # 看要导多少单元
    %PY% scripts\v2\落地\加密事实层.py --from-raw --resume         # 可重建区（先跑这个）
    %PY% scripts\v2\落地\加密事实层.py --from-lake --resume        # 存量基线（后跑；会跳过已由 raw 落好的日）
    %PY% scripts\v2\落地\加密事实层.py --date 2026-10-23 --from-raw # 单日重做
    %PY% scripts\v2\落地\加密事实层.py --verify --against-lake     # 校验 + 与旧库逐值对拍
    %PY% scripts\v2\落地\加密事实层.py --self-test                 # 纯函数/契约自检（可红）

## 退出码（`.agents\docs\CLI接口规范.md`）
    0 成功 ｜ 1 有失败/校验不过 ｜ 2 参数错（`_cli` 守卫）｜ 3 未捕获异常/撞库锁（`日志.Log.run` 兜底）
"""
from __future__ import annotations

import argparse
import datetime as _dt          # 🔴 模块级别名（2026-10-29 会话接手修复）：`emit_day_source`
                                #    里用 `_dt.date.fromisoformat` 拼 `_raw_covered`，而当时**只有**
                                #    函数内的局部 `import datetime as _dt`（且那是 self_test 的作用域）
                                #    ⇒ 抛 NameError ⇒ 被 `except Exception: pass` 吞掉 ⇒ `_raw_covered`
                                #    恒空 ⇒ 所有「原始层没覆盖到该日」的单元被归成 `source_skipped`
                                #    而**不是** `raw_short`（第六类 `source_window_expired` 从此永不生成）。
                                #    ⚠️ 这正是本文件开头那条纪律的反面样本：**except 里不许只 pass**。
                                #    门禁「未定义名检查」是唯一抓到它的判据（其余判据全绿 ⇒ 假绿）。
import hashlib
import json
import os
import shutil
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

if sys.stdout is not None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                            # noqa: BLE001
        pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))          # scripts\v2
from 路径 import ROOT, FACT_ROOT, lake_dir as lak_dir                     # noqa: E402
from 日志 import setup as _日志setup                                       # noqa: E402
from lakedb import lake_attach, notify_backup                             # noqa: E402
import _cryptosrc as CS                                                    # noqa: E402
import 原始层 as RAWLAYER                                                  # noqa: E402
from _cli import emit_envelope as _emit_envelope                           # noqa: E402
#   ↑ JSON envelope 的**唯一实现**在共享层 `_cli`（门禁「跨域写登记」D3：同职责只许一份）

CMD = "加密事实层"
_LOG = _日志setup(CMD)
TOOL_VERSION = "加密事实层/1.0.0"

# ---------------------------------------------------------------- 契约常量

FACT_CRYPTO: Path = FACT_ROOT / "crypto"
STATE_DIR: Path = ROOT / "_state"
PROGRESS_PATH: Path = STATE_DIR / "加密事实层进度.json"
INVENTORY_PATH: Path = STATE_DIR / "加密事实层_期望清单.json"
#: 原始层上线日（AGENTS.md「定位」节：D 盘原始层 **2026-10-13** 才上线）。
#: 用途：把「源侧从来没有」与「我们取过但不够」分开 —— 见 `emit_day_source` 里 `source_never_had`。
#: 实测（2026-10-30）：`rebuildable=False` 且 kind 空的 **14,911** 条里，**14,873** 落在这天之前。
RAW_LAYER_START = "2026-10-13"
#: **源侧保留窗口**（天）。crypto 的 REST 历史只保留 ~30 天（源侧硬约束，不是我们的选择）⇒
#: 早于「今天 − 该值」的 `raw_short` 永远等不到重取窗口 ⇒ 归 `source_window_expired`（不可救，
#: 与 `source_never_had` 同属"历史事实"，但成因不同：那个是"从来没有"，这个是"有过但过期了"）。
SOURCE_RETENTION_DAYS = 30
RUNNING_PATH: Path = STATE_DIR / "加密事实层_填充中.json"
RAWPLAN_PATH: Path = STATE_DIR / "加密事实层_原始层窗口.json"
CONFLICT_PATH: Path = FACT_CRYPTO / "_state" / "source_conflicts.json"
STAGE_ROOT: Path = FACT_CRYPTO / "_stage"
DUCK_SPILL: Path = ROOT / "_tmp" / "duck_spill"

#: 业务层 5 张表 → 事实层列契约（**逐列同名同型**，与 `加密日更.DDL` 同序）
DATASETS: dict[str, dict] = {
    "kline": {
        "day_col": "ts", "freq_layer": True, "order_by": "symbol, ts",
        "key_cols": ("symbol", "ts"),
        "cols": ("symbol", "freq", "ts", "open", "high", "low", "close", "volume",
                 "quote_volume", "trades", "taker_buy_volume", "taker_buy_quote_volume",
                 "source"),
        "types": ("VARCHAR", "VARCHAR", "TIMESTAMP", "DOUBLE", "DOUBLE", "DOUBLE",
                  "DOUBLE", "DOUBLE", "DOUBLE", "BIGINT", "DOUBLE", "DOUBLE", "VARCHAR"),
    },
    "funding": {
        "day_col": "funding_time", "freq_layer": False, "order_by": "symbol, funding_time",
        "key_cols": ("symbol", "funding_time"),
        "cols": ("symbol", "funding_time", "funding_rate", "mark_price", "source"),
        "types": ("VARCHAR", "TIMESTAMP", "DOUBLE", "DOUBLE", "VARCHAR"),
    },
    "open_interest": {
        "day_col": "ts", "freq_layer": False, "order_by": "symbol, ts",
        "key_cols": ("symbol", "ts"),
        "cols": ("symbol", "period", "ts", "sum_open_interest",
                 "sum_open_interest_value", "source"),
        "types": ("VARCHAR", "VARCHAR", "TIMESTAMP", "DOUBLE", "DOUBLE", "VARCHAR"),
    },
    "long_short": {
        "day_col": "ts", "freq_layer": False, "order_by": "symbol, kind, ts",
        "key_cols": ("symbol", "kind", "ts"),
        "cols": ("symbol", "kind", "period", "ts", "long_account", "short_account",
                 "long_short_ratio", "source"),
        "types": ("VARCHAR", "VARCHAR", "VARCHAR", "TIMESTAMP", "DOUBLE", "DOUBLE",
                  "DOUBLE", "VARCHAR"),
    },
    "taker_ratio": {
        # 🔴 **7 列**（方案 §5 P1 写的 "taker 6" 是错的；旧库 `DESCRIBE ducklake_crypto.taker_ratio`
        # 实测 7 列：symbol/period/ts/buy_vol/sell_vol/buy_sell_ratio/source）。
        # 2026-10-28 Lead 转 dev-rebuild 的实测发现时按旧库为准对齐 —— 列数/列名/列序一致是硬要求
        # （v2 侧是 `INSERT … BY NAME SELECT * FROM parquet`，缺列直接报错或丢列）。
        "day_col": "ts", "freq_layer": False, "order_by": "symbol, ts",
        "key_cols": ("symbol", "ts"),
        "cols": ("symbol", "period", "ts", "buy_vol", "sell_vol", "buy_sell_ratio", "source"),
        "types": ("VARCHAR", "VARCHAR", "TIMESTAMP", "DOUBLE", "DOUBLE", "DOUBLE",
                  "VARCHAR"),
    },
    # 归档源 5m 统计族（10 列，旧库 DESCRIBE 实测）。2026-10-28 Lead 要求纳入：
    # 不纳入 ⇒ v2 建好后这张表是空的（旧库实测 1,463,188 行 / 2026-10-12~10-25）。
    # 来源口径：raw 侧只有 `加密归档源.py` 的**归档 CSV 通道**（`SYM.metrics`），
    # 属边界 2 明令不进本层的"第二套清洗" ⇒ 本层对它**一律 lake_baseline / rebuildable=false**，
    # 并在 `source_detail` 点名原因（不静默、也不假装可重建）。
    "metrics_5m": {
        "day_col": "ts", "freq_layer": False, "order_by": "symbol, period, ts",
        "key_cols": ("symbol", "period", "ts"),
        "cols": ("symbol", "period", "ts", "sum_open_interest", "sum_open_interest_value",
                 "count_toptrader_long_short_ratio", "sum_toptrader_long_short_ratio",
                 "count_long_short_ratio", "sum_taker_long_short_vol_ratio", "source"),
        "types": ("VARCHAR", "VARCHAR", "TIMESTAMP", "DOUBLE", "DOUBLE", "DOUBLE",
                  "DOUBLE", "DOUBLE", "DOUBLE", "VARCHAR"),
    },
}
DATASET_ORDER = tuple(DATASETS)
#: 🔴 **归档源数据集**（2026-11-04，DEF-20261102-09）：它们的原始层 ident 是 `<SYM>.metrics`
#: （S3 zip 归档），**不是 REST 链** ⇒ `plan_days()` / `classify_ident()` 全过滤掉，
#: 于是 `--from-raw` 对它们恒 0 单元、事实层只剩旧库基线（150 只 / 43,200 行 @10-25），
#: 而库里有 524 只 / 149,091 行 ⇒ 「事实层 = 可重建凭证」断链、C15 常红。
#: 现在补一条 `raw → 事实层` 的物化路径：解析**复用 `加密归档源.py`**（唯 一份清洗），
#: 本层只负责落 parquet + `_meta`（`rebuildable=True`，因为源字节就在原始层里）。
ARCHIVE_DATASETS: tuple[str, ...] = ("metrics_5m",)
#: 归档 ident 的后缀（`原始层.iter_stored` 已去掉 `.gz`）
ARCHIVE_IDENT_SUFFIX = ".metrics"
#: 事实层的 `<freq>` 白名单 = **在役 8 档**（正本 = `加密日更.DEFAULT_FREQS`，判据侧 F1c 对拍）。
#:
#: 🔴 **不能写成 `tuple(_cryptosrc.BINANCE_INTERVALS)`**（2026-10-28 实测踩到）：
#: 那张表是 Binance 的**全部 15 个 interval**（含 `3m/2h/6h/12h/3d/1w/1M`），而业务层只用 8 个；
#: 更致命的是 **`1M`（月线）在 Windows 上会与 `1m` 解析成同一个目录**（大小写不敏感）⇒
#: `--verify` 把 `kline/1m` 扫了两遍，单元数 22,949 变 **25,441**（实测）。契约的 `<freq>` 集合
#: 是判据字段，必须精确等于产线在跑的那 8 档。
FREQS: tuple[str, ...] = ("1m", "5m", "15m", "30m", "1h", "4h", "8h", "1d")
#: `_meta.json` 必填键（缺一即判红；只许加不许改 → `.agents\docs\契约冻结清单.md`）
META_KEYS = ("source_kind", "source_detail", "cover", "rows", "sha256",
             "generated_at", "rebuildable", "tool_version")
SOURCE_KINDS = ("raw", "lake_baseline")
#: 一个"单元" = 一天×一档（kline）或 一天×一数据集（其余）
Unit = tuple[str, str, str]           # (dataset, freq|"", "YYYY-MM-DD")

BULK_MIN_DAYS = 8

_KNOWN_FLAGS = (
    "--plan", "--from-lake", "--from-raw", "--verify", "--date", "--start", "--end",
    "--datasets", "--freqs", "--dry-run", "--resume", "--json", "--help", "--self-test",
    "--limit", "--full", "--sample", "--against-lake", "--raw-wins-always",
    "--skip-mem-guard", "--keep-stage", "--refresh-inventory", "--rebuild-progress",
    "--emit-day-source", "--emit-raw-fuller", "--baseline-lake", "--quiet", "--symbols",
    "--check-daysource", "--merge-vision",
)
_VALUE_FLAGS = ("--date", "--start", "--end", "--datasets", "--freqs", "--limit", "--sample",
                 "--baseline-lake", "--symbols")


def log(msg: str) -> None:
    r"""人读输出 → stderr（envelope 恒走 stdout）；同一条落 `logs\<日>\<run>.jsonl`。"""
    print(msg, file=sys.stderr, flush=True)
    _LOG.info(msg, quiet=True)


def _emit(ok: bool, data=None, code: str = "", msg: str = "") -> None:
    r"""JSON envelope 打印 —— **实现只有一份**，在共享层 `_cli.emit_envelope`。

    🔴 2026-10-29（会话接手轮 / 门禁「跨域写登记」D3）：这里原来有一份私有 `emit_json`，
    与 `加密日更.py` 等 7 处各抄一份，D3 把「JSON envelope」列为**只许一份实现** ⇒ 判「基线外新文件」。
    两条不好的修法：① 借 `加密日更.emit_json` —— 它的 `command` 写死成 `加密日更`，
    会把 envelope 的 `command` 字段改错（契约破坏）；② 换个名字重写 —— 那是绕开判据。
    ⇒ 正解 = 放共享层 `_cli.py`、调用方传自己的 `CMD`；本函数只做参数转发，不含任何格式逻辑。
    """
    _emit_envelope(CMD, ok, data=data, code=code, msg=msg)


# ---------------------------------------------------------------- 小工具

def unit_key(u: Unit) -> str:
    return f"{u[0]}|{u[1] or '-'}|{u[2]}"


def parse_unit_key(k: str) -> Unit:
    ds, fq, d = k.split("|")
    return (ds, "" if fq == "-" else fq, d)


def fact_dir(dataset: str, freq: str, root: Path | None = None) -> Path:
    base = Path(root) if root is not None else FACT_CRYPTO
    return base / dataset / freq if DATASETS[dataset]["freq_layer"] else base / dataset


def fact_path(dataset: str, freq: str, day: str, root: Path | None = None) -> Path:
    return fact_dir(dataset, freq, root) / day[:7] / f"{day}.parquet"


def meta_path(dataset: str, freq: str, day: str, root: Path | None = None) -> Path:
    return fact_dir(dataset, freq, root) / day[:7] / f"{day}_meta.json"


def atomic_write_json(path: Path, obj) -> None:
    """原子写 JSON：同目录 `.json.tmp` → `os.replace`（**不许裸 `open(p,'w')`**，已知陷阱 8）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    raw = json.dumps(obj, ensure_ascii=False, indent=1, default=str).encode("utf-8")
    with open(tmp, "wb") as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def file_sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for blk in iter(lambda: f.read(1 << 22), b""):
            h.update(blk)
    return h.hexdigest()


def parquet_facts(p: Path, day_col: str):
    """读 parquet **元数据**（不解列）→ `(rows, cover_start, cover_end)`。

    为什么要读它而不是信自己写的数：`rows` 写进 `_meta` 之后必须**能被文件本身反驳**
    —— 本仓"写库路径不能只信返回值"（AGENTS 已知陷阱 5）在文件层的同款要求。
    """
    import pyarrow.parquet as pq
    pf = pq.ParquetFile(str(p))
    md = pf.metadata
    n = int(md.num_rows)
    idx = None
    for i, name in enumerate(md.schema.names):
        if name == day_col:
            idx = i
            break
    lo = hi = None
    if idx is not None:
        for rg in range(md.num_row_groups):
            st = md.row_group(rg).column(idx).statistics
            if st is None or st.min is None or st.max is None:
                continue
            lo = st.min if lo is None or st.min < lo else lo
            hi = st.max if hi is None or st.max > hi else hi
    return n, lo, hi


def _iso(v) -> str | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(v, date):
        return v.strftime("%Y-%m-%d")
    return str(v)


def day_list(lo: str, hi: str) -> list[str]:
    d, e = date.fromisoformat(lo), date.fromisoformat(hi)
    out = []
    while d <= e:
        out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def month_bounds(month: str) -> tuple[str, str]:
    y, m = int(month[:4]), int(month[5:7])
    lo = date(y, m, 1)
    hi = date(y + (1 if m == 12 else 0), 1 if m == 12 else m + 1, 1)
    return lo.isoformat(), hi.isoformat()


#: 基线库目录覆盖（`--baseline-lake`）。None ⇒ 走 `lakedb.LAKES["crypto"]`。
#: 🔴 **P4 切库后必看**（2026-10-29 实测）：`LAKES["crypto"]` 已指向 `ducklake_crypto_v2`
#: （= 我自己产物的副本），冻结基线在 `E:/A-data/_old_ducklake_crypto_20261028`。
#: 判"旧库行数 / 逐值对拍"若还走 `lake_attach("crypto")`，比对就是**自指**的
#: （实测：`--from-raw` 一度拿 v2 当"旧库"，于是所有单元都"恰好相等"）。
BASELINE_LAKE: Path | None = None

#: 冻结基线库（P4 切库时旧库改名到此）。**默认就用它**，而不是 `LAKES["crypto"]`。
FROZEN_BASELINE: Path = ROOT / "_old_ducklake_crypto_20261028"   # 盘符唯一来源 = 路径.py（门禁 D1）


def resolve_baseline_lake() -> Path | None:
    """决定"旧库/基线"到底连哪：**让"忘了带参数"落在安全方向**（Lead 2026-10-29 纪律）。

    今晚已经三度栽在"自指"上（`LAKES["crypto"]` 被 P4 指到 v2 = 我自己产物的副本 ⇒
    所有"与旧库对拍"都变成拿自己比自己，全绿但全错）。所以：
      ① 显式 `--baseline-lake` ⇒ 听它的；
      ② 否则若能找到冻结基线目录 ⇒ **默认用它**（安全方向：最坏是"少看了 v2"，不是"自欺"）；
      ③ 否则若 `LAKES["crypto"]` 指向的目录名里带 `_v2` ⇒ **fail-closed 拒绝**（宁可报错，
         也不静默拿派生库当基线）；
      ④ 其余情况 ⇒ 用 `LAKES["crypto"]`（未切库时的正常态）。
    """
    if BASELINE_LAKE is not None:          # ① 显式参数优先
        return BASELINE_LAKE
    if FROZEN_BASELINE.exists():
        return FROZEN_BASELINE
    try:
        _d = str(lak_dir("crypto"))
    except Exception:                                            # noqa: BLE001
        return None
    if "_v2" in _d or "v2" == Path(_d).name[-2:]:
        raise SystemExit(
            "拒绝运行：`LAKES['crypto']` 指向派生库（%s），且找不到冻结基线 %s ⇒ "
            "「与旧库对拍」会变成拿自己比自己（假绿）。请显式给 --baseline-lake <冻结基线目录>"
            % (_d, FROZEN_BASELINE))
    return None


def connect_lake(*, read_only: bool = True):
    """挂旧库（**只读**）。资源上限照 AGENTS 硬约束 8：本机 31.9GB ⇒ 4GB 级 + 溢写。"""
    import duckdb
    DUCK_SPILL.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute("SET threads=4")
    con.execute("SET memory_limit='4GB'")
    con.execute(f"SET temp_directory='{DUCK_SPILL.as_posix()}'")
    con.execute("SET autoinstall_known_extensions=false")
    con.execute("SET autoload_known_extensions=false")
    # ⚠️ `use=True` **必须显式给**：`lake_attach` 的缺省是 `use = not ro` ⇒ 只读挂载时
    # 不会 USE，裸表名（`FROM kline`）会报 "Table with name kline does not exist"
    # （`加密归档源.py` 踩过同款，2026-10-28 本脚本再踩一次）。
    # 🔴 **唯一入口**（Lead 2026-10-30 第十五种形态「修复不彻底」）：
    #    `resolve_baseline_lake()` 早就建好（显式参数 → 冻结基线 → 指向 `_v2` 则 fail-closed），
    #    但 `--plan` 这条路径**没走它** ⇒ 2026-10-30 05:50 一次 `--plan` 把 v2 当旧库，
    #    把 `_state\加密事实层_期望清单.json` 写成 v2 口径（`lake_rows=941,889,958` vs 冻结基线
    #    `941,282,237`，差 607,721 = A1）—— **污染的是 F2 的判据输入**，比"读错数"严重一档。
    #    ⇒ 从此**所有**连库都从这里出：任何新路径都不许自己 `lake_attach`。
    _bl = resolve_baseline_lake()
    if _bl is not None:
        # 🔴 第 4 次「修复不彻底」（Lead 2026-10-30）：前三次修的是「**连哪个库**」（路径），
        #    这一次是「**DuckDB 允不允许连**」—— 冻结基线的 catalog 硬绑着它当年的数据路径，
        #    ATTACH 时必须带 `OVERRIDE_DATA_PATH true`，否则报
        #    `DATA_PATH ... does not match existing data path in the catalog`。
        #    ⚠️ 该开关由 `lakedb.lake_attach` 在环境变量 **`ADATA_LAKE_OVERRIDE_DATA_PATH=1`**
        #       时自动加上（**不是** `OVERRIDE_DATA_PATH` 这个环境变量名！DuckDB 只认 ATTACH 参数）。
        #    ⇒ **不让调用方记这个**（"忘了带参数要落在安全方向"）：这里临时置位、用完还原。
        _need_ov = os.environ.get("ADATA_LAKE_OVERRIDE_DATA_PATH", "").strip().lower() not in (
            "1", "true", "yes", "on")
        if _need_ov:
            os.environ["ADATA_LAKE_OVERRIDE_DATA_PATH"] = "1"
        try:
            lake_attach(con, "crypto", ro=read_only, use=True,
                        catalog_override=_bl / "catalog.db",
                        data_override=_bl / "data")
        finally:
            if _need_ov:
                os.environ.pop("ADATA_LAKE_OVERRIDE_DATA_PATH", None)
    else:
        lake_attach(con, "crypto", ro=read_only, use=True)
    return con


def connect_stage():
    """**独立的暂存连接**（不挂 lake）。

    为什么要单独一条连接：旧库是**只读**挂载的（`ATTACH ... READ_ONLY`），而挂载后
    `USE crypto` 会让裸 `CREATE TABLE` 落到**那个只读库**上 ⇒ 直接
    `Cannot execute statement of type "CREATE" on database "crypto" which is attached in
    read-only mode!`（2026-10-28 实测一次）。from-raw 只用 lake 读 `symbol_meta` 与行数清单，
    暂存表一律落这条自己的连接（内存为主 + `temp_directory` 溢写到 E 盘）。
    """
    import duckdb
    DUCK_SPILL.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute("SET threads=4")
    con.execute("SET memory_limit='4GB'")
    con.execute(f"SET temp_directory='{DUCK_SPILL.as_posix()}'")
    con.execute("SET autoinstall_known_extensions=false")
    con.execute("SET autoload_known_extensions=false")
    return con


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------- 台账 / 心跳

def load_progress() -> dict:
    try:
        doc = json.loads(PROGRESS_PATH.read_text(encoding="utf-8"))
        if isinstance(doc, dict) and isinstance(doc.get("units"), dict):
            return doc
    except Exception:                                            # noqa: BLE001
        pass
    return {"schema": 1, "tool": TOOL_VERSION, "started_at": _now(),
            "updated_at": _now(), "units": {}, "runs": []}


def save_progress(doc: dict) -> None:
    doc["updated_at"] = _now()
    atomic_write_json(PROGRESS_PATH, doc)


class Heartbeat:
    """`.填充中` 心跳 —— 让"填充到一半"与"填充坏了"在判据里长得不一样。

    质检 F2 只在**心跳新鲜**（≤ `STALE_S`）时把"期望集合里还缺的日"记 WARN（填充中），
    否则记 FAIL。进程死了 ⇒ 心跳停 ⇒ 一小时自动转红（**fail-closed 有界衰减**，
    不是"永久绿"）。这是"自动化承诺必须带判据"的直接落地。
    """

    STALE_S = 3600

    def __init__(self, total: int, argv: list[str]):
        self.total = int(total)
        self.done = 0
        self.doc = {"schema": 1, "pid": os.getpid(), "argv": list(argv or []),
                    "started_at": _now(), "updated_at": _now(),
                    "total": self.total, "done": 0, "tool": TOOL_VERSION}

    def beat(self, done: int | None = None) -> None:
        if done is not None:
            self.done = int(done)
        self.doc.update(updated_at=_now(), done=self.done, total=self.total)
        atomic_write_json(RUNNING_PATH, self.doc)

    def close(self) -> None:
        try:
            RUNNING_PATH.unlink()
        except FileNotFoundError:
            pass
        except Exception as e:                                   # noqa: BLE001
            log(f"  ⚠️ 清心跳标记失败（不影响数据）：{type(e).__name__}: {e}")


def load_conflicts() -> dict:
    try:
        doc = json.loads(CONFLICT_PATH.read_text(encoding="utf-8"))
        if isinstance(doc, dict):
            doc.setdefault("schema", 1)
            doc.setdefault("items", [])
            return doc
    except Exception:                                            # noqa: BLE001
        pass
    return {"schema": 1, "items": [], "tool": TOOL_VERSION}


def save_conflicts(doc: dict) -> None:
    items = doc.get("items") or []
    counts: dict[str, int] = {}
    for it in items:
        counts[it.get("kind", "?")] = counts.get(it.get("kind", "?"), 0) + 1
    doc["counts"] = counts
    doc["total"] = len(items)
    doc["generated_at"] = _now()
    doc["tool"] = TOOL_VERSION
    doc["policy"] = (
        "raw 行数 >= 旧库行数 ⇒ 写 raw 版（rebuildable=true），差异记 raw_fuller；"
        "raw 行数 < 旧库行数且库里有基线 ⇒ **保留基线**（rebuildable=false），记 raw_short；"
        "旧库没有而 raw 有 ⇒ 写 raw 版，记 raw_only。"
        "默认口径见脚本 docstring「两边都有该以谁为准」；--raw-wins-always 切到方案字面口径。")
    atomic_write_json(CONFLICT_PATH, doc)


# ---------------------------------------------------------------- 旧库清单（P2.0 / F2 期望集合）

def lake_inventory(con) -> dict:
    """旧库实测清单：`{(dataset, freq, day): rows}`。

    ⚠️ 一次全表 `GROUP BY`（kline 9.36 亿行实测 **25s**）；比"逐日 count"（22,933 × 0.5s
    ≈ 3 小时）便宜两个数量级 —— 后者正是这次要把病治掉的那件事本身。
    """
    inv: dict[Unit, int] = {}
    for ds, spec in DATASETS.items():
        t0 = time.time()
        if spec["freq_layer"]:
            sql = (f"SELECT freq, CAST({spec['day_col']} AS DATE) AS d, count(*) AS n "
                   f"FROM {ds} GROUP BY freq, d ORDER BY freq, d")
            for r in con.execute(sql).fetchall():
                inv[(ds, str(r[0]), str(r[1]))] = int(r[2])
        else:
            sql = (f"SELECT CAST({spec['day_col']} AS DATE) AS d, count(*) AS n "
                   f"FROM {ds} GROUP BY d ORDER BY d")
            for r in con.execute(sql).fetchall():
                inv[(ds, "", str(r[0]))] = int(r[1])
        log(f"  旧库清单 {ds:14s} 累计 {len(inv)} 单元  {time.time() - t0:5.1f}s")
    return inv


# ---------------------------------------------------------------- 原始层清单（P2.0 可重建集合）

def classify_ident(ident: str) -> Unit | None:
    """原始层 ident → `(dataset, freq, "")`；不属 REST 链口径 ⇒ `None`。

    口径（**故意严格**，多一个字都算另一条通道）：
      · `SYM.klines.<freq>`，freq ∈ `FREQS`（`klines.5m_A` / `klines.5m_test` / 缺 freq 一律不认）；
      · `SYM.funding` / `SYM.open_interest` / `SYM.taker_ratio`；
      · `SYM.long_short.<kind>`，kind ∈ `_cryptosrc.LONG_SHORT_KINDS`；
      · `.csv` 结尾（归档 CSV 通道）、`SYM.fundingRate`、`SYM.markPriceKlines`、`SYM.metrics`、
        无点 ident（`exchange_info` 快照）⇒ **None**（见 docstring「已知边界 2」）。
    """
    if ident.endswith(".csv"):
        # 🔴 2026-10-29（生产就绪轮，B 方案）：**vision 静态站的 CSV 分片要算进"可重建集合"**。
        #    原口径把 `.csv` 一律当"另一条通道"忽略 ⇒ 只有静态站才有的标的（退市 / API 取不到）
        #    永远进不了事实层。现在认两种归档名：
        #        `<SYM>.klines.<IV>.csv`   （月度档）
        #        `<SYM>.klines.<IV>.d.csv` （日度档，`.d` 只为避开"月首那天与月度档同名"）
        #    其余 CSV（fundingRate / metrics / markPriceKlines）**仍然不算** —— 它们不是 kline 口径。
        base = ident[:-4]                            # 去掉 .csv
        if base.endswith(".d"):
            base = base[:-2]                         # 去掉日度标记 .d
        p = base.split(".")
        if len(p) == 3 and p[1] == "klines" and p[2] in FREQS:
            return ("kline", p[2], "")
        return None
    parts = ident.split(".")
    if len(parts) < 2:
        return None
    kind = parts[1]
    if kind == "klines":
        return ("kline", parts[2], "") if len(parts) == 3 and parts[2] in FREQS else None
    if kind == "funding" and len(parts) == 2:
        return ("funding", "", "")
    if kind == "open_interest" and len(parts) == 2:
        return ("open_interest", "", "")
    if kind == "taker_ratio" and len(parts) == 2:
        return ("taker_ratio", "", "")
    if kind == "long_short" and len(parts) == 3 and parts[2] in CS.LONG_SHORT_KINDS:
        return ("long_short", "", "")
    return None


def _cover_window(meta: dict) -> tuple[str, str] | None:
    """`.meta` → 该文件**真的含有数据**的日区间 `(起, 止含)`（UTC naive，按日闭区间）。

    🔴 **只认 `cover.src == "payload"`**（2026-10-28 实测踩到的假覆盖）：
    `cover` 有两个来源，语义完全不同（正本 `落地\\_原始层助手.cover_of_chunks`）：
      · `src="payload"` —— 从**载荷字节里扫出来的时间戳** min/max，"不夸大的那个"；
      · `src="chunks"`  —— 扫不出来（典型：**空载荷**）⇒ 退回**请求参数**推的窗口。
    实测：`0GUSDT.funding` 2019 年那份请求的是 `2019-01-01~2019-12-31`，载荷是空的
    （该标的 2025 年才上市）⇒ 拿 'chunks' 当覆盖会凭空造出 **252 个"可重建日"**，
    而按它们跑回放只会得到 0 行。⇒ 非 payload 一律视为**未证明覆盖**（不夸大）。
    少认的后果只是"这些日退回基线"（安全方向）；多认的后果是"声称可重建却重建不出"。

    🔴 **2026-10-29 追加尾裁**：`landed_day_ms`（= `unit_windows` 的 `cover_end` 来源）
    **之前的日子一律不认**。这是"半截分片"（`raw_half_shard`）被判出来的依据。

    ⚠️ **尾裁的副作用（2026-10-29 实测，别忘）**：尾裁会让某些 ident 的 `want_days` 变**不连续**
    （例：只剩 `10-22..10-26`，中间 `10-19~10-21` 被裁掉）⇒ `raw_replay_units` 拼出**跨空洞窗口**
    ⇒ `_fetch_*` 在原始层找不到端点匹配的分片 ⇒ **整标失败**
    （实测：`BTCUSDT.klines.5m 2026-10-19~2026-10-21：窗口端点对不上`）。
    教训（Lead 2026-10-29）：**任何"裁剪/过滤/丢弃"类改动，验收清单必须加一条
    「被裁掉的部分在边界处如何处理」** —— 只验"修复要生效"会漏掉副作用。
    """
    cov = meta.get("cover") if isinstance(meta, dict) else None
    # 🔴 D-a（Lead 2026-10-30 批）：**源侧明示 partial 的分片不许当可重建依据**。
    #    实证：`1000FLOKIUSDT.klines.5m` 10-19 分片 `cover.partial=True` + 顶层 `partial=True`，
    #    载荷只有部分数据；`unit_windows` 按注入的 `params._partial` 把它丢了（**回放侧是对的**），
    #    而本函数只看 `cover.src` ⇒ 认它完整覆盖 ⇒ `raw_plan()` 过度声称"可重建"。
    #    两层口径必须一致：partial ⇒ `None`（不可重建）。影响面实测：10-19~10-26 只翻 3 个单元。
    if isinstance(meta, dict) and (bool((cov or {}).get("partial")) or bool(meta.get("partial"))):
        return None
    # 🔴 2026-10-29（生产就绪轮，B 方案）：**vision 静态站的 CSV 分片**要认。
    #    它们的 `cover.src` 是 `vision-zip`（月度档）/ `caller`（日度档，zips 的文件名就是那天），
    #    与 REST 的 `payload` 不同 —— 但对归档文件来说**文件名本身就是权威覆盖**（zip 只装那段），
    #    不会犯「按请求参数夸大覆盖」那个错（那才是 `payload` 白名单要防的）。
    #    只对 `.csv` 形态开这个口子：非 CSV 的 `caller` 仍然不认（保持原安全方向）。
    _src = (cov or {}).get("src") if isinstance(cov, dict) else None
    _is_vision_csv = str((meta or {}).get("ident") or "").endswith(".csv")
    if not (isinstance(cov, dict) and (
            cov.get("src") == "payload"
            or (_is_vision_csv and _src in ("vision-zip", "caller")))):
        return None
    a, b = str(cov.get("start") or "")[:10], str(cov.get("end") or "")[:10]
    if not a or not b or b < a:
        return None
    # 🔴 **落层时刻尾裁**（2026-10-29，Lead 批准；`DEF-20261024-03` 同一判断）：
    #    分片是"请求发出那一刻"落层的，源侧物理上没有未来 ⇒ 落层瞬间之后的字节**不可能**在里面。
    #    `cover` 只到**日**粒度 ⇒ 一份 `cover={10-21..10-21}` 的文件可能只有 89/96 根。
    #    判据与 `_cryptosrc.unit_windows` **完全同一处**：`landed_day_ms(meta)`（该函数就是
    #    `unit_windows` 用的那个 `cover_end` 来源），语义 = 能作答到哪一刻（UTC 日 00:00 上界）。
    #    实测（15m/2026-10-21）：528 份分片里 **327 份**落层 UTC 日 ≤ 覆盖末日 ⇒ 载荷 57~89 根，
    #    真正齐全的只有 202 只 —— 不裁的话期望清单会把它们算成"可重建"，
    #    而回放侧（正确地）拒绝 ⇒ 两层口径打架，产出"半截却被标 raw_fuller"的单元。
    try:
        import _cryptosrc as _CS
        ce = _CS.landed_day_ms(meta)
    except Exception:                                        # noqa: BLE001
        ce = None
    if ce is not None:
        # 该分片能完整作答的最后一日 = 落层日的前一日（落层日当天本身不完整）
        ce_day = str(ce)[:10] if isinstance(ce, str) else None
        if ce_day is None:
            import datetime as _dt
            ce_day = _dt.datetime.utcfromtimestamp(int(ce) / 1000).strftime("%Y-%m-%d")
        import datetime as _dt2
        _ce = (_dt2.date.fromisoformat(ce_day) - _dt2.timedelta(days=1)).isoformat()
        if _ce < b:
            b = _ce
        if b < a:
            return None                     # 整份都落在落层日之内 ⇒ 连一整天都给不出
    return a, b


def _purge_stale(conflicts: dict, prog: dict, pd: dict) -> tuple[int, int]:
    """剔掉**已失效**的账本条目（自愈；不静默）。

    两类失效（2026-10-28 实测遇到，别让它们把判据永久染红）：
      ① 差异账本里 (档,日) 已不在"可重建区/partial 区"里 —— 典型成因是**口径修正后**
         那天不再算 raw 覆盖（本文档「只认 payload 覆盖」那条把 2019 年 funding 的
         252 个假可重建日剔掉后，之前留下的 `raw_only` 条目就成了孤儿）；
      ② 进度台账里登记过、但**磁盘上已经没有那个单元**（文件被合理删除/重做过）。
    返回 `(剔除的差异条数, 剔除的进度条数)`。
    """
    # `pd` 的键就是 `(dataset, freq)`（见 `plan_days`），值里有 `raw`/`partial` 两个日集合
    keep_by_group = {(k[0], k[1] or ""): (set(v.get("raw") or ()) | set(v.get("partial") or ()))
                     for k, v in (pd or {}).items()}
    n_c = 0
    if isinstance(conflicts.get("items"), list) and keep_by_group:
        before = len(conflicts["items"])
        kept = []
        for it in conflicts["items"]:
            key = (it.get("dataset"), it.get("freq") or "")
            days = keep_by_group.get(key)
            if days is not None and it.get("day") not in days:
                n_c += 1
                continue
            kept.append(it)
        conflicts["items"] = kept
        if n_c:
            log(f"  ⚠️ 差异账本剔除 {n_c} 条**已失效**条目（该 (档,日) 已不在可重建区/"
                f"partial 区，多为口径修正后的孤儿）—— 原 {before} 条 → 现 {len(kept)} 条")
    # ③ 条目与**当前 `_meta` 的决定**矛盾 ⇒ 剔除（比"重跑一遍才知道"更靠谱的自愈）
    n_x = 0
    if isinstance(conflicts.get("items"), list):
        kept2 = []
        for it in conflicts["items"]:
            ds, fq, day = it.get("dataset"), it.get("freq") or "", it.get("day")
            doc = _meta_doc(ds, fq, day) or {}
            sk, kind = str(doc.get("source_kind") or ""), str(it.get("kind") or "")
            if sk == "raw" and kind == "raw_short":
                n_x += 1                      # 现在是 raw 版，却记着"保留基线"
                continue
            if sk == "lake_baseline" and kind in ("raw_fuller", "raw_only"):
                n_x += 1                      # 现在是基线版，却记着"写 raw"
                continue
            kept2.append(it)
        if n_x:
            conflicts["items"] = kept2
            log(f"  ⚠️ 差异账本剔除 {n_x} 条**与当前 `_meta` 决定矛盾**的条目"
                f"（口径/载荷变化留下的旧判断）")
    n_p = 0
    if isinstance(prog.get("units"), dict):
        for k in list(prog["units"]):
            ds, fq, day = parse_unit_key(k)
            if not meta_path(ds, fq, day).exists():
                del prog["units"][k]
                n_p += 1
        if n_p:
            log(f"  ⚠️ 进度台账剔除 {n_p} 条**文件已不存在**的记录（磁盘为准）")
    return n_c, n_p


def raw_plan(*, refresh: bool = False, datasets=None, freqs=None) -> dict:
    """原始层 REST 链清单（**逐 ident 逐文件的覆盖窗口**）：`{"stamp","groups","files"}`。

    枚举 `原始层.iter_stored`（**不解压**），再逐文件读一次 `.meta`（小 sidecar）把
    "这份文件覆盖哪几天"读出来 —— 100k 份 sidecar 实测 ~2 分钟，结果缓存到
    `_state\加密事实层_原始层窗口.json`（`stamp` 变了或 `--refresh-inventory` 才重算）。

    🔴 关键事实（**推翻"可重建只有 191 天"**）：191 是 raw 的**日目录**数，不是覆盖天数。
    实际有大量**年/月宽段请求**（实测 `1000FLOKIUSDT.klines.5m` 一份文件覆盖
    2023-05-06~2023-12-31、`*.funding` 有整年窗口）⇒ 可重建天数远大于 191。真值只能按
    `.meta` 窗口算，**不许拿目录数当覆盖数**。

    🔴 **2026-11-10（层次一 · 按组收窄；老板批的"源头优化"第一步）**：
    `datasets` / `freqs` 给了就**只读命中组的 `.meta`**。`classify_ident()` 是**纯字符串解析、
    零 I/O** ⇒ 过滤本身免费，而且**语义精确**（命中组仍然读它的**全部**文件 ⇒ `plan_days` 的
    `raw`/`partial`/`windows`/`idents` 四个键与全量**逐值相同**；判据 =
    `工作区/加密域重构_W5/_probe_plan_equiv.py --check`）。
    实测（2026-11-10，523,177 份文件）：全量读 484,652 份 `.meta` = **354s**；
    只做 `kline|1d`（B10 回填的口径）时 ~31k 份 ≈ **23s（~15×）**。

    ⚠️ **不做"按日收窄"**（故意不做，别后来加）：`.meta` 的 `cover.start` 可能**早于**它
    所在的 day 目录（"落层日 ≠ 数据日"，见 `_dedupe_idents` 注释）⇒ 不读 `.meta` 就
    **无法判断**一份文件是否覆盖目标日 ⇒ 按日过滤会改变 `idents`/`windows` 与
    `raw`/`partial` 集合（等价性判据当场红）。按日收窄要靠"原始层索引"（层次二）。

    🔴 **缓存改成按组记 stamp（`schema 2`）**：每组的指纹 = `文件数|最大 day`（枚举时**免费**
    得到）。某组没变就复用该组，不再因"原始层任意一处增删"而全量重算 —— 旧 `schema 1` 的
    全局 `stamp` 正是那个"牵一发动全身"的设计（实测回滚删 2 个分片 ⇒ 全量重算 354s）。
    """
    # ① 枚举（唯一必须走盘的部分；523k 文件 ≈ 57s）—— 顺手按组归集，`classify_ident` 不命中即丢
    by_group: dict[str, list] = {}
    files = 0
    newest = ""
    for day, ident, _p in RAWLAYER.iter_stored("crypto"):
        files += 1
        if day > newest:
            newest = day
        key = classify_ident(ident)
        if key is None:
            continue
        by_group.setdefault(f"{key[0]}|{key[1] or '-'}", []).append((day, ident))
    stamp = f"{files}|{newest}"

    # ② 每组的变更指纹（免费）：文件数 + 该组最大 day
    gstamp = {gk: f"{len(v)}|{(max(d for d, _ in v) if v else '')}" for gk, v in by_group.items()}

    want_ds = set(datasets) if datasets else None
    want_fq = set(freqs) if freqs else None

    def _want(gk: str) -> bool:
        ds, _, fq = gk.partition("|")
        if fq == "-":
            fq = ""
        if want_ds is not None and ds not in want_ds:
            return False
        # 与 `from_raw` 的 `groups` 过滤**同口径**：`freqs` 只筛 kline（统计族 freq 位是空的）
        if ds == "kline" and want_fq is not None and fq not in want_fq:
            return False
        return True

    # ③ 读缓存（只认 schema 2；旧 schema 1 当 miss，重算一次就升上来）
    cached: dict = {}
    if not refresh:
        try:
            _d0 = json.loads(RAWPLAN_PATH.read_text(encoding="utf-8"))
            if _d0.get("schema") == 2 and isinstance(_d0.get("groups"), dict):
                cached = _d0["groups"]
        except Exception:                                        # noqa: BLE001
            pass

    groups: dict = {}
    n_meta = n_noproof = n_reuse = 0
    for gk, items in by_group.items():
        _c = cached.get(gk)
        _hit = bool(_c) and _c.get("stamp") == gstamp[gk] and isinstance(_c.get("idents"), dict)
        if not _want(gk):
            if _hit:                     # 不在本次范围：缓存有效就原样留着（下次别的范围能用）
                groups[gk] = _c
            continue
        if _hit:
            groups[gk] = _c
            n_reuse += 1
            continue
        ds, _, fq = gk.partition("|")
        fq = "" if fq == "-" else fq
        idents: dict = {}
        for day, ident in items:
            meta = RAWLAYER.read_meta("crypto", day, ident) or {}
            n_meta += 1
            win = _cover_window(meta)
            if win is None:
                n_noproof += 1
            idents.setdefault(ident, []).append(
                {"dir": day, "s": win[0] if win else None, "e": win[1] if win else None,
                 "partial": bool(meta.get("partial")),
                 "src": str((meta.get("cover") or {}).get("src") or "")})
        groups[gk] = {"dataset": ds, "freq": fq, "idents": idents, "stamp": gstamp[gk]}

    doc = {"schema": 2, "stamp": stamp, "files": files, "metas": n_meta,
           "reused": n_reuse, "no_proof": n_noproof, "tool": TOOL_VERSION,
           "generated_at": _now(), "groups": groups}
    atomic_write_json(RAWPLAN_PATH, doc)
    log(f"原始层窗口清单：{files} 份文件 / 读 .meta {n_meta} 份 / 复用缓存 {n_reuse} 组 "
        f"→ {len(groups)} 组（收窄 datasets={sorted(want_ds) if want_ds else '全部'}"
        f" freqs={sorted(want_fq) if want_fq else '全部'}；其中 {n_noproof} 份"
        f"**载荷里扫不出覆盖**⇒ 不认作可重建，交基线兜）")
    return doc


def plan_days(plan: dict) -> dict:
    """`{(dataset,freq): {"raw": set(day), "partial": set(day), "windows": n, "idents": n}}`。

    `partial` 的日子**不进**期望集合（见 docstring「已知边界 5」），单列出来点名。
    """
    out: dict[tuple[str, str], dict] = {}
    for g in plan["groups"].values():
        key = (g["dataset"], g["freq"] or "")
        rec = out.setdefault(key, {"raw": set(), "partial": set(), "windows": 0, "idents": 0})
        rec["idents"] += len(g["idents"])
        for files in g["idents"].values():
            for f in files:
                if not f.get("s") or not f.get("e"):
                    continue
                rec["windows"] += 1
                ds = set(day_list(f["s"], f["e"]))
                if f.get("partial"):
                    rec["partial"] |= ds
                else:
                    rec["raw"] |= ds
        rec["partial"] -= rec["raw"]          # 有非 partial 分片覆盖的日算"可重建"
    return out


# ---------------------------------------------------------------- --from-lake

def _q(p) -> str:
    return str(p).replace("'", "''")


def _wipe(p: Path) -> None:
    if p.exists():
        shutil.rmtree(p, ignore_errors=True)


def _safe_unlink(p: Path) -> None:
    try:
        p.unlink()
    except Exception:                                            # noqa: BLE001
        pass


def _export_sql(dataset: str, where: str, extra_col: str = "") -> str:
    cols = ", ".join(DATASETS[dataset]["cols"])
    sel = f"{cols}{(', ' + extra_col) if extra_col else ''}"
    return f"SELECT {sel} FROM {dataset} WHERE {where}"


def _write_unit_meta(dataset: str, freq: str, day: str, *, source_kind: str,
                     source_detail: str, rows_expected: int | None,
                     err: list[str], root: Path | None = None,
                     rows_baseline: int | None = None,
                     rows_added: int | None = None) -> tuple[int, str]:
    """footer 读回 + 写 `_meta.json`（原子）。返回 `(真实行数, sha256)`。

    `rows_expected` 是**独立来源**的期望行数（旧库清单 / raw 解析计数）：与文件真实行数
    不等 ⇒ 记一条 `err`（**不改期望值去凑**，fail-closed）。
    `root` 只给自检用（默认 = 事实层根 `FACT_CRYPTO`）。

    🔴 2026-11-11（DEF-20261111-16）：**合并写**（`--symbols` 分批）与**零量裁剪**是已生效的
    两个策略，它们让「文件行数 == 旧库行数」这个等式**天然不成立**（实测 42 个单元：27 个
    `rows = lake_rows + 本批新增`、15 个 `rows = lake_rows - 3`）。此前只有中文 `source_detail`
    写着这两个数，判据 `F5` 只能按 `lake_rows` 严格比 ⇒ **42 条假阳性**。
    这里把两个数落成**结构化字段**（`rows_baseline` = 保留的旧行数、`rows_added` = 本批新增行数），
    判据直接读字段做精确算术；历史单元没有这两个键 ⇒ 判据回落到解析旧判词（不是放宽）。
    只在真的合并写时传（纯 raw / 纯基线单元传 None ⇒ `_meta` 与旧形态逐字节同构）。
    """
    p = fact_path(dataset, freq, day, root)
    n, lo, hi = parquet_facts(p, DATASETS[dataset]["day_col"])
    day0 = f"{day} 00:00:00"
    meta = {
        "source_kind": source_kind,
        "source_detail": source_detail,
        "cover": {"start": _iso(lo) or day0, "end": _iso(hi) or day0},
        "rows": int(n),
        "sha256": file_sha256(p),
        "generated_at": _now(),
        "rebuildable": source_kind == "raw",
        "tool_version": TOOL_VERSION,
    }
    # 只在真合并写时才出现（默认 None ⇒ 键不出现，历史形态不变；F3a 只查必需键在不在）
    if rows_baseline is not None:
        meta["rows_baseline"] = int(rows_baseline)
    if rows_added is not None:
        meta["rows_added"] = int(rows_added)
    atomic_write_json(meta_path(dataset, freq, day, root), meta)
    if rows_expected is not None and int(rows_expected) != int(n):
        err.append(f"{unit_key((dataset, freq, day))}：文件 {n} 行 ≠ 期望 {rows_expected} 行"
                   f"（{source_kind}）")
    return n, meta["sha256"]


def _meta_doc(dataset: str, freq: str, day: str) -> dict | None:
    try:
        doc = json.loads(meta_path(dataset, freq, day).read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else None
    except Exception:                                            # noqa: BLE001
        return None


def _meta_ok(dataset: str, freq: str, day: str) -> bool:
    """默认跳过判据：文件 + meta 都在，meta 8 键齐、rows 为整数。
    **不做** sha 复算（那是 `--verify` 的活）—— 逐文件 sha 会让"续跑"变成重活。
    """
    if not fact_path(dataset, freq, day).exists():
        return False
    doc = _meta_doc(dataset, freq, day)
    return bool(doc) and all(k in doc for k in META_KEYS) and isinstance(doc.get("rows"), int)


def from_lake(con, opts: dict, prog: dict, hb: Heartbeat | None,
              inv: dict, raw_cov: dict) -> dict:
    """存量基线导出（P2.A）。"""
    res = {"units": 0, "rows": 0, "skipped": 0, "failed": [], "raw_done_skipped": 0}
    want = opts.get("days")
    ds_filter = opts.get("datasets") or DATASET_ORDER
    fq_filter = opts.get("freqs") or FREQS
    todo = []
    for (ds, fq, day), n in sorted(inv.items()):
        if ds not in ds_filter or (ds == "kline" and fq not in fq_filter):
            continue
        if want is not None and day not in want:
            continue
        cov = raw_cov.get((ds, fq)) or set()
        if day in cov and (_meta_doc(ds, fq, day) or {}).get("source_kind") == "raw":
            # 已由原始层落好（**可重建**）⇒ 不许用基线覆盖它（那会把 rebuildable 降级）。
            # 🔴 例外（2026-10-29）：**显式  指定要重做那几天时服从 force** ——
            #    半截分片修好后要用基线把旧的坏 raw 版盖回去，正是走这条路。
            if not (opts.get("force") and want is not None and day in want):
                res["raw_done_skipped"] += 1
                continue
        if not opts.get("force") and _meta_ok(ds, fq, day):
            res["skipped"] += 1
            continue
        todo.append((ds, fq, day))
    log(f"旧库清单 {len(inv)} 单元 → 本次待导 {len(todo)}"
        f"（已由 raw 落好跳过 {res['raw_done_skipped']}｜已完成跳过 {res['skipped']}）")
    if not todo:
        return res
    if opts.get("limit"):
        todo = todo[:int(opts["limit"])]
        log(f"  --limit {opts['limit']} ⇒ 只做前 {len(todo)} 个")
    if opts.get("dry_run"):
        by: dict[tuple[str, str], list[str]] = {}
        for ds, fq, d in todo:
            by.setdefault((ds, fq), []).append(d)
        for (ds, fq), ds_days in sorted(by.items()):
            log(f"  [dry-run] {ds:14s} {fq or '-':4s} {len(ds_days):5d} 天 "
                f"{min(ds_days)}..{max(ds_days)} → {fact_dir(ds, fq)}")
        return res

    by_month: dict[tuple[str, str, str], list[str]] = {}
    for ds, fq, d in todo:
        by_month.setdefault((ds, fq, d[:7]), []).append(d)
    total = len(todo)
    done = 0
    t_all = time.time()
    for (ds, fq, month), days in sorted(by_month.items()):
        days = sorted(days)
        mlo, mhi = month_bounds(month)
        if len(days) >= BULK_MIN_DAYS:
            got = _export_month_partitioned(con, ds, fq, month, days, mlo, mhi, inv, res, opts)
        else:
            got = _export_days_direct(con, ds, fq, days, inv, res)
        for day, rows, sha in got:
            prog["units"][unit_key((ds, fq, day))] = {
                "rows": rows, "sha256": sha, "source_kind": "lake_baseline", "at": _now()}
            res["units"] += 1
            res["rows"] += rows
        done += len(days)
        if hb is not None:
            hb.beat(done * 100 // max(1, total))
        save_progress(prog)
        el = time.time() - t_all
        eta = el / max(1, done) * max(0, total - done) / 60
        log(f"  {ds:14s} {fq or '-':4s} {month} {len(days):3d} 天｜进度 {done}/{total}"
            f"｜已用 {el / 60:.1f}min｜剩约 {eta:.1f}min")
    return res


def _where_day(ds: str, day: str) -> tuple[str, list]:
    spec = DATASETS[ds]
    lo = f"{day} 00:00:00"
    hi = f"{(date.fromisoformat(day) + timedelta(days=1)).isoformat()} 00:00:00"
    return f"{spec['day_col']} >= ? AND {spec['day_col']} < ?", [lo, hi]


def _export_days_direct(con, ds: str, fq: str, days: list[str], inv: dict,
                        res: dict) -> list[tuple[str, int, str]]:
    """逐日一条 `COPY`（`--date` 单日重做 / 小月份走这条）。"""
    spec = DATASETS[ds]
    out = []
    for day in days:
        where, params = _where_day(ds, day)
        if spec["freq_layer"]:
            where = "freq = ? AND " + where
            params = [fq] + params
        p = fact_path(ds, fq, day)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".parquet.tmp")
        sql = (f"COPY ({_export_sql(ds, where)} ORDER BY {spec['order_by']}) "
               f"TO '{_q(tmp)}' (FORMAT parquet, COMPRESSION zstd)")
        try:
            row = con.execute(sql, params).fetchone()
            n_copy = int(row[0]) if row else None
            os.replace(tmp, p)
        except Exception as e:                                   # noqa: BLE001
            _safe_unlink(tmp)
            res["failed"].append(f"{unit_key((ds, fq, day))}：导出失败 "
                                 f"{type(e).__name__}: {str(e).splitlines()[0][:160]}")
            log(f"  ✗ {ds} {fq or '-'} {day} 导出失败：{type(e).__name__}: {str(e)[:140]}")
            continue
        exp = inv.get((ds, fq, day))
        if exp is not None and n_copy is not None and exp != n_copy:
            res["failed"].append(f"{unit_key((ds, fq, day))}：COPY 写 {n_copy} 行 ≠ 旧库 count {exp}")
        err: list[str] = []
        n, sha = _write_unit_meta(ds, fq, day, source_kind="lake_baseline",
                                  source_detail=_lake_detail(ds, fq, day),
                                  rows_expected=exp, err=err)
        res["failed"].extend(err)
        out.append((day, n, sha))
    return out


def _export_month_partitioned(con, ds: str, fq: str, month: str, days: list[str],
                              mlo: str, mhi: str, inv: dict, res: dict,
                              opts: dict) -> list[tuple[str, int, str]]:
    """一条查询导出整月，`PARTITION_BY(_day)` 出每日一个文件 → 逐日 `os.replace` 落位。

    为什么值得这层中转：逐日导出实测 **1.4s/单元**（22,933 单元 ≈ 9 小时），其中 ~0.5s 是
    DuckLake **每次带谓词查询都要过一遍 45,772 条文件元数据**的固定成本（水位报告 A4/A5）。
    按月合成一条查询把这笔固定成本摊掉 ⇒ 同样的活降到 1 小时量级（实测 1m 2026-10：27 天
    17.8M 行 / 553MB / **27.9s**）。
    """
    spec = DATASETS[ds]
    stage = STAGE_ROOT / ds / (fq or "_") / month
    _wipe(stage)
    stage.mkdir(parents=True, exist_ok=True)
    where = f"{spec['day_col']} >= ? AND {spec['day_col']} < ?"
    params: list = [mlo, mhi]
    if spec["freq_layer"]:
        where = "freq = ? AND " + where
        params = [fq] + params
    inner = _export_sql(ds, where, extra_col=f"CAST({spec['day_col']} AS DATE) AS _day")
    sql = (f"COPY ({inner} ORDER BY {spec['order_by']}) TO '{_q(stage)}' "
           f"(FORMAT parquet, COMPRESSION zstd, PARTITION_BY (_day))")
    t0 = time.time()
    try:
        con.execute(sql, params)
    except Exception as e:                                       # noqa: BLE001
        res["failed"].append(f"{ds}|{fq or '-'}|{month}：月度导出失败 {type(e).__name__}: "
                             f"{str(e).splitlines()[0][:160]}")
        log(f"  ✗ {ds} {fq or '-'} {month} 月度导出失败：{type(e).__name__}: {str(e)[:140]}")
        return []
    want = set(days)
    out, found = [], set()
    for pdir in sorted(stage.glob("_day=*")):
        day = pdir.name.split("=", 1)[1]
        if day not in want:
            # 月度导出必然覆盖整月 ⇒ **已完成的天**也会出现分区，那是正常的（不覆盖它、不报错）。
            # 只有"旧库清单里根本没有这一天"才是真异常（必须点名）。
            if (ds, fq, day) in inv:
                res["already"] = res.get("already", 0) + 1
                continue
            res["failed"].append(f"{unit_key((ds, fq, day))}：旧库清单无此日但导出有分区 {pdir.name}")
            continue
        found.add(day)
        parts = sorted(pdir.glob("*.parquet"))
        dest = fact_path(ds, fq, day)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if len(parts) == 1:
            os.replace(parts[0], dest)
        else:                                    # 罕见：一个分区多文件 ⇒ 合并一次（保契约）
            tmp = dest.with_suffix(".parquet.tmp")
            con.execute(f"COPY (SELECT * FROM read_parquet('{_q(pdir / '*.parquet')}') "
                        f"ORDER BY {spec['order_by']}) TO '{_q(tmp)}' "
                        f"(FORMAT parquet, COMPRESSION zstd)")
            os.replace(tmp, dest)
        err: list[str] = []
        n, sha = _write_unit_meta(ds, fq, day, source_kind="lake_baseline",
                                  source_detail=_lake_detail(ds, fq, day),
                                  rows_expected=inv.get((ds, fq, day)), err=err)
        res["failed"].extend(err)
        out.append((day, n, sha))
    for day in sorted(want - found):
        res["failed"].append(f"{unit_key((ds, fq, day))}：旧库清单有、月度导出里没有这个分区")
    if not opts.get("keep_stage"):
        _wipe(stage)
    log(f"    月度 {month} 导出 {len(out)}/{len(want)} 天  {time.time() - t0:5.1f}s")
    return out


def _delivery_map(con) -> dict:
    """`{symbol: delivery_date | None}` —— 标的的**退市日**（`symbol_meta.delivery_date`）。

    🔴 2026-11-10（Lead 批 C · **零量裁剪的作用域修正**，第 2 版）：
    `trim_trailing_zero_bars` 的"尾部"是**取数窗口**的尾部，不是**标的生命**的尾部。

    ⚠️ **抽象层级必须在「日」上，不能落在「标的」上**（第 1 版就错在这里，靠小样本验抓到）：
    第 1 版返回 `{symbol: bool}`（整只是否已退市）⇒ `AERGOUSDT` 的 `max(ts)=2026-06-30`、
    今天 11-10 ⇒ 判成"已退市" ⇒ `allow_trim=True` ⇒ 把 **2025-03-28~04-15 这 19 天
    （在退市日之前、属存续期中间）** 的零成交日也裁了。
    ⇒ 正确判据**逐日**：只有当**本次取数窗口的最后一天 ≥ 退市日**时才许裁
    （见 `_raw_group` 里 `_allow_trim` 的计算）。

    ⚠️ **基线库 `symbol_meta` 没有 `status` / `delivery_date` 列**（实测 `BinderException`）
    ⇒ **不能假设基线库有**，靠**在役 v2 库**兜住；读不到就是 `None` ⇒ 调用方按"不裁"处理
    （fail-open 到保留：多留一根可查，少留一根不可恢复）。
    """
    out: dict = {}

    def _load(c, tag: str) -> None:
        try:
            for sym, dd in c.execute(
                    "SELECT symbol, try_cast(delivery_date AS TIMESTAMP) FROM symbol_meta"
            ).fetchall():
                if sym not in out or dd is not None:
                    out[sym] = dd
        except Exception as e:                                   # noqa: BLE001
            log(f"  ⚠️ 读 {tag} symbol_meta 失败（{type(e).__name__}）"
                f"⇒ 退市日未知 ⇒ **保留**零量尾（fail-open）")

    _load(con, "基线库")          # ⚠️ 基线库多半没这两列（BinderException），正常
    try:
        import duckdb as _duck
        from lakedb import lake_attach as _la
        _c2 = _duck.connect()
        _c2.execute("SET autoinstall_known_extensions=false; SET autoload_known_extensions=false")
        _c2.execute("SET memory_limit='2GB'")
        _c2.execute("SET threads=2")
        try:
            _la(_c2, "crypto", ro=True, use=True)
            _load(_c2, "在役 v2 库")
        finally:
            _c2.close()
    except Exception as e:                                       # noqa: BLE001
        log(f"  ⚠️ 补读在役 v2 库失败（{type(e).__name__}）⇒ 退市日只用基线库")
    return out


def _lake_detail(ds: str, fq: str, day: str) -> str:
    spec = DATASETS[ds]
    cond = f"freq='{fq}' AND " if spec["freq_layer"] else ""
    return (f"ducklake_crypto.{ds} WHERE {cond}{spec['day_col']} ∈ [{day} 00:00, +1d)"
            f"（**存量基线**：无原始字节可重放 ⇒ 物理不可复算）")


# ---------------------------------------------------------------- --from-raw

def _raw_engine():
    """延迟 import `加密日更`（复用它的解析/清洗/窗口；只在这条路径上付这份开销）。"""
    import importlib
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    return importlib.import_module("加密日更")


def _onboard_map(con) -> dict:
    """`{symbol: onboard TIMESTAMP}` —— **基线库 ∪ 在役 v2 库**（v2 优先）。

    🔴 2026-11-10（C3 回归修复的**前置**）：`connect_lake()` 挂的是**冻结基线库**，
    它的 `symbol_meta` 是"当时的可交易快照"（实测 **528 行、不含任何退市标的**）⇒
    `MYROUSDT` / `VANRYUSDT` / `AGIXUSDT` 这些退市标的**拿不到 onboard** ⇒
    `_raw_group` 里"上市前不进 planned 分母"那条修不动（实测改完仍是 81/79）。
    在役 v2 库的 `symbol_meta` 已被 B10 扩到 **689 行（含 SETTLING + delivery_date）**，
    才是 onboard/status 的真源 ⇒ **并集：基线库打底，v2 覆盖**。
    """
    out: dict = {}
    try:
        out = {r[0]: r[1] for r in con.execute(
            "SELECT symbol, try_cast(onboard_date AS TIMESTAMP) FROM symbol_meta").fetchall()}
    except Exception as e:                                       # noqa: BLE001
        log(f"  ⚠️ 读基线库 symbol_meta 失败（统计族上市下界退回窗口起点）："
            f"{type(e).__name__}: {e}")
    # 在役 v2 库（含退市标的）—— 单独连一次，读不到就退回只用基线库（安全方向）
    try:
        import duckdb as _duck
        from lakedb import lake_attach as _la
        _c2 = _duck.connect()
        _c2.execute("SET autoinstall_known_extensions=false; SET autoload_known_extensions=false")
        _c2.execute("SET memory_limit='2GB'")
        _c2.execute("SET threads=2")
        try:
            _la(_c2, "crypto", ro=True, use=True)
            for s, d in _c2.execute(
                    "SELECT symbol, try_cast(onboard_date AS TIMESTAMP) FROM symbol_meta").fetchall():
                if d is not None:
                    out[s] = d
        finally:
            _c2.close()
    except Exception as e:                                       # noqa: BLE001
        log(f"  ⚠️ 补读在役 v2 库 symbol_meta 失败（{type(e).__name__}: {e}）"
            f"⇒ onboard 只用基线库（退市标的的上市下界将缺失）")
    return out


def _archive_engine():
    """延迟 import `加密归档源`（**归档解析的唯一实现**；本层不重写清洗 —— 边界 2）。"""
    import importlib
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    return importlib.import_module("加密归档源")


def archive_raw_days(ds: str, *, days: set[str] | None = None) -> dict[str, list[Path]]:
    """原始层里该归档数据集的 `{day: [载荷文件…]}`（`.meta`/`.patched` 不算）。"""
    if ds not in ARCHIVE_DATASETS:
        return {}
    out: dict[str, list[Path]] = {}
    for day, ident, path in RAWLAYER.iter_stored("crypto"):
        if not ident.endswith(ARCHIVE_IDENT_SUFFIX):
            continue
        if days is not None and day not in days:
            continue
        out.setdefault(day, []).append(path)
    return {k: sorted(v) for k, v in sorted(out.items())}


def archive_fact_upsert(ds: str, day: str, rows, *, replace: bool = False,
                        source_detail: str = "", root: Path | None = None) -> dict:
    r"""把 `rows`（`DATASETS[ds]["cols"]` 形状）并入事实层该日 parquet + 写 `_meta.json`。

    `replace=True` ⇒ 整天用 `rows` 重写；否则与已有文件按 `key_cols` 合并（**新值覆盖旧值**）。
    原子：先写 `<name>.parquet.tmp` 再 `os.replace`（AGENTS 硬约束 3：不许非原子写事实层）。

    🔴 **缩水守卫（fail-closed）**：写出来的行数 **< 已有文件行数** ⇒ **拒绝写**、保留旧文件、
    返回 `shrunk=True`。理由与 `--load-day` 的缩水护栏同源：事实层是"可重建"的凭证，
    允许它变小 = 允许静默丢数据（DEF-20261102-09 的反面：那次正是"事实层比库薄"）。
    """
    import duckdb
    import pandas as pd
    cols = DATASETS[ds]["cols"]
    keys = DATASETS[ds]["key_cols"]
    p = fact_path(ds, "", day, root)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.parent / (p.name + ".tmp")          # `<day>.parquet.tmp`（`Fact.unit` 会跳过它）
    df = pd.DataFrame(list(rows), columns=list(cols))
    con = duckdb.connect()
    try:
        con.execute("SET threads=2")
        con.execute("SET memory_limit='1GB'")
        con.execute("SET autoinstall_known_extensions=false")
        con.execute("SET autoload_known_extensions=false")
        con.register("_new", df)
        n_before = 0
        if p.is_file():
            n_before = int(con.execute(
                f"SELECT count(*) FROM read_parquet('{p.as_posix()}')").fetchone()[0])
        if p.is_file() and not replace:
            src = (f"SELECT {', '.join(cols)} FROM ("
                   f"SELECT {', '.join(cols)}, 0 AS _pri FROM read_parquet('{p.as_posix()}') "
                   f"UNION ALL SELECT {', '.join(cols)}, 1 AS _pri FROM _new) "
                   f"QUALIFY row_number() OVER (PARTITION BY {', '.join(keys)} "
                   f"ORDER BY _pri DESC) = 1")
        else:
            src = f"SELECT {', '.join(cols)} FROM _new"
        con.execute(f"COPY ({src}) TO '{tmp.as_posix()}' (FORMAT PARQUET)")
        n_after = int(con.execute(
            f"SELECT count(*) FROM read_parquet('{tmp.as_posix()}')").fetchone()[0])
        if n_after < n_before:
            try:
                tmp.unlink()
            except OSError:
                pass
            log(f"    ⚠️ {ds}/{day} 拒绝写：物化后 {n_after:,} 行 < 已有 {n_before:,} 行"
                f"（缩水守卫；保留旧文件）")
            return {"rows": n_before, "rows_new": n_after, "shrunk": True, "written": 0}
        os.replace(tmp, p)
    finally:
        con.close()
    err: list[str] = []
    _p_meta_root = root
    # `_write_unit_meta` 只用 `FACT_CRYPTO`；自检时把 root 传进去（`path` 用同一个 root）
    n, sha = _write_unit_meta(ds, "", day,
                              source_kind="raw",
                              source_detail=source_detail or "raw:crypto 归档源（S3 zip）",
                              rows_expected=None, err=err, root=_p_meta_root)
    return {"rows": int(n), "rows_before": n_before, "sha256": sha,
            "shrunk": False, "written": 1, "meta_errors": err}


def archive_fact_merge(ds: str, day: str, rows, *, source_detail: str = "",
                       root: Path | None = None) -> dict:
    r"""把归档通道解析出的 `rows` **并入**事实层该日 parquet（DEF-20261111-91）。

    与 `archive_fact_upsert` 的差别只有一处、但很关键：**`_meta` 的 `source_kind` 按
    "文件里到底有没有非 raw 派生行"决定**，不写死 `raw`：

      · 旧单元 `source_kind == "raw"` ⇒ 旧行与新行**都来自 raw**（本函数的调用方只喂
        归档源解析结果）⇒ 整单元继续保持 `raw`/`rebuildable=True`；
      · 否则（`lake_baseline` / 无旧文件但有保留行）⇒ 记 `lake_baseline`（与
        `--from-raw` 的「合并写降级」同一取舍：**宁可少声称可重建，也不假绿**）。

    合并写的两个实数落成结构化字段 `rows_baseline` / `rows_added`（DEF-20261111-16 同族），
    判据 F5 直接读字段做**精确算术**（不是区间）；判词文本同时带「保留的 N 行」「本次只新增
    M 行」，供没有任何结构化字段的历史单元走文本兜底。

    🔴 为什么需要它（缺陷单实测）：归档源 `land_funding_month` 原来只写
    **原始层 + 业务层、跳过事实层** ⇒ 2026-11-11 从 vision 月档回填的 4 只退市/清算标的
    （690 行）进不了事实层，事实层 61 个单元比业务层薄 ⇒ `C15` 与 `--verify` 判红，
    而 `--from-raw` 的 REST 通道又把归档 CSV 的 ident 显式映射成 `None`（不在本层口径内）
    ⇒ 归档回填的数据**没有任何入口**能同步事实层。本函数就是那个入口。

    缩水守卫、原子写（`.tmp` + `os.replace`）与 `archive_fact_upsert` 同源。
    """
    import duckdb
    import pandas as pd
    cols = list(DATASETS[ds]["cols"])
    keys = list(DATASETS[ds]["key_cols"])
    p = fact_path(ds, "", day, root)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.parent / (p.name + ".tmp")          # `<day>.parquet.tmp`（`Fact.unit` 会跳过它）
    df = pd.DataFrame(list(rows), columns=cols)
    con = duckdb.connect()
    try:
        con.execute("SET threads=2")
        con.execute("SET memory_limit='1GB'")
        con.execute("SET autoinstall_known_extensions=false")
        con.execute("SET autoload_known_extensions=false")
        con.register("_new", df)
        n_before = 0
        prev_kind = ""
        if p.is_file():
            n_before = int(con.execute(
                f"SELECT count(*) FROM read_parquet('{p.as_posix()}')").fetchone()[0])
            try:
                prev_kind = str(json.loads(meta_path(ds, "", day, root).read_text(
                    encoding="utf-8")).get("source_kind") or "")
            except Exception:                                    # noqa: BLE001
                prev_kind = ""
        # 保留的旧行数 = 旧文件里**键不在本批**的行（本批键与之相同则被新值覆盖，不算保留）
        n_keep = 0
        if p.is_file():
            cond = " AND ".join(f"n.{k} = o.{k}" for k in keys)
            n_keep = int(con.execute(
                f"SELECT count(*) FROM read_parquet('{p.as_posix()}') o "
                f"WHERE NOT EXISTS (SELECT 1 FROM _new n WHERE {cond})").fetchone()[0])
        src = (f"SELECT {', '.join(cols)} FROM ("
               f"SELECT {', '.join(cols)}, 0 AS _pri FROM read_parquet('{p.as_posix()}') "
               f"UNION ALL SELECT {', '.join(cols)}, 1 AS _pri FROM _new) "
               f"QUALIFY row_number() OVER (PARTITION BY {', '.join(keys)} "
               f"ORDER BY _pri DESC) = 1") if p.is_file() else (
               f"SELECT {', '.join(cols)} FROM _new")
        con.execute(f"COPY ({src}) TO '{tmp.as_posix()}' (FORMAT PARQUET)")
        n_after = int(con.execute(
            f"SELECT count(*) FROM read_parquet('{tmp.as_posix()}')").fetchone()[0])
        if n_after < n_before:
            try:
                tmp.unlink()
            except OSError:
                pass
            log(f"    ⚠️ {ds}/{day} 拒绝写：物化后 {n_after:,} 行 < 已有 {n_before:,} 行"
                f"（缩水守卫；保留旧文件）")
            return {"rows": n_before, "rows_new": n_after, "shrunk": True, "written": 0}
        os.replace(tmp, p)
    finally:
        con.close()
    n_added = n_after - n_keep
    kind = "raw" if prev_kind == "raw" else ("lake_baseline" if n_keep > 0 else "raw")
    detail = source_detail or "raw:crypto 归档源 vision 月档（增量并入）"
    if n_keep:
        detail += (f"｜本次只新增 {n_added:,} 行（保留的 {n_keep:,} 行原属 "
                   f"`{prev_kind or '（无 _meta）'}`，本次未重放）")
    err: list[str] = []
    n, sha = _write_unit_meta(ds, "", day,
                              source_kind=kind,
                              source_detail=detail,
                              rows_expected=n_after, err=err, root=root,
                              rows_baseline=(n_keep or None),
                              rows_added=(n_added if n_keep else None))
    return {"rows": int(n), "rows_before": n_before, "rows_added": n_added,
            "rows_baseline": n_keep, "source_kind": kind, "sha256": sha,
            "shrunk": False, "written": 1, "meta_errors": err}


def materialize_archive_day(ds: str, day: str, files: list[Path], E) -> dict:
    """把**一天的归档 zip 全部**解析成事实层（`replace=True`：以原始层为准整天重写）。"""
    d = date.fromisoformat(day)
    rows: list[tuple] = []
    failed: list[str] = []
    for path in files:
        ident = path.name[:-3] if path.name.endswith(".gz") else path.name
        if not ident.endswith(ARCHIVE_IDENT_SUFFIX):
            continue
        sym = ident[: -len(ARCHIVE_IDENT_SUFFIX)]
        try:
            payload = RAWLAYER.read("crypto", day, ident)
            if payload is None:
                failed.append(f"{sym}: 原始层读不到 {ident}")
                continue
            _name, text = E.read_zip_csv(payload, expect_name=E.metrics_csv_name(sym, d))
            rs, _dup = E.parse_metrics_csv(text, symbol=sym, day=d)
        except Exception as ex:                                  # noqa: BLE001
            failed.append(f"{sym}: {type(ex).__name__}: {str(ex)[:120]}")
            continue
        rows.extend(rs)
    if not rows:
        return {"day": day, "files": len(files), "rows": 0, "symbols": 0,
                "unit": False, "failed": failed[:5], "n_failed": len(failed)}
    n_ok = len(files) - len(failed)
    out = archive_fact_upsert(
        ds, day, rows, replace=True,
        source_detail=(f"raw:crypto 归档源 S3 zip（{n_ok}/{len(files)} 份 `<SYM>.metrics.gz`；"
                       f"解析复用 `加密归档源`，唯 一份清洗）"))
    out.update({"day": day, "files": len(files), "symbols": n_ok,
                "unit": bool(out.get("written")), "failed": failed[:5],
                "n_failed": len(failed)})
    return out


def from_raw_archive(opts: dict, prog: dict, res: dict) -> None:
    """`--from-raw` 的**归档源数据集**分支（2026-11-04，DEF-20261102-09）。

    为什么必须补这条：`metrics_5m` 的事实层原来**只**由 `--from-lake` 导出旧库基线（150 只 /
    43,200 行 @10-25），而原始层里躺着 524 份 `*.metrics.gz` ⇒ 「事实层 = 可重建凭证」对这个
    数据集是断的（C15 常红 1 个单元、`--verify` 也点不出名）。
    幂等口径与 REST 链**逐条相同**：`--date` 显式点名 ⇒ 强制重做；否则只做
    "没有 meta / meta 不是 raw"的日。
    """
    ds_list = [d for d in (opts.get("datasets") or DATASET_ORDER) if d in ARCHIVE_DATASETS]
    if not ds_list:
        return
    E = _archive_engine()
    want = opts.get("days")
    for ds in ds_list:
        days = archive_raw_days(ds, days=want)
        if not days:
            log(f"  归档源 {ds}：原始层没有可物化的日"
                + (f"（过滤 {len(want)} 天）" if want else "") + " ⇒ 跳过")
            continue
        todo = []
        for day in days:
            doc = _meta_doc(ds, "", day) or {}
            if not (opts.get("force") or not _meta_ok(ds, "", day)
                    or doc.get("source_kind") != "raw"):
                continue
            todo.append(day)
        res["skipped"] += len(days) - len(todo)
        log(f"  ▶ 归档源 {ds}：{len(todo)}/{len(days)} 天待物化"
            f"（原始层 {min(days)}..{max(days)}；已完成跳过 {len(days) - len(todo)}）")
        if opts.get("dry_run"):
            continue
        for day in todo:
            out = materialize_archive_day(ds, day, days[day], E)
            if out.get("n_failed"):
                res.setdefault("archive_failed", []).extend(
                    f"{ds}/{day}/{x}" for x in out["failed"])
                res["archive_failed_count"] = (res.get("archive_failed_count") or 0) + out["n_failed"]
            if not out["unit"]:
                res["failed"].append(
                    f"{ds}/{day}：归档源物化失败（{out['n_failed']} 个文件解析失败，0 行落盘）"
                    + (f"：{out['failed'][:2]}" if out.get("failed") else ""))
                continue
            res["units"] += 1
            res["rows"] += out["rows"]
            doc = _meta_doc(ds, "", day) or {}
            prog["units"][unit_key((ds, "", day))] = {
                "rows": out["rows"], "sha256": doc.get("sha256", ""),
                "source_kind": "raw", "at": _now()}
            log(f"    {ds} {day}：{out['rows']:,} 行（{out['symbols']} 只，"
                f"文件 {out['files']}，解析失败 {out['n_failed']}）"
                + (f"｜**缩水被拒**（保留 {out['rows']:,} 行旧文件）" if out.get("shrunk") else ""))


def from_raw(con, opts: dict, prog: dict, hb: Heartbeat | None,
             inv: dict) -> dict:
    """可重建区（P2.B）：原始层 REST 链 → 复用日更链的解析/清洗 → 天×档一份。

    2026-11-04（DEF-20261102-09）追加**归档源数据集**分支（`metrics_5m`）：它的原始层 ident
    是 `<SYM>.metrics`（S3 zip），不是 REST 链 ⇒ 走 `from_raw_archive()`（解析仍然复用
    `加密归档源.py`，本层只落 parquet + `_meta`）。
    """
    E = _raw_engine()
    period = E.STATS_PERIOD
    http = CS.RawReplayClient(domain="crypto", log=log)
    onboard = _onboard_map(con)
    delivery = _delivery_map(con)          # Lead 批 C：零量裁剪按**退市日**逐日判
    stage_con = connect_stage()          # 暂存表落**自己的**连接（旧库是只读挂载）
    want = opts.get("days")
    ds_filter = opts.get("datasets") or DATASET_ORDER
    fq_filter = opts.get("freqs") or FREQS
    # 🔴 2026-11-10（层次一）：把范围**传进** `raw_plan` —— 只读命中组的 `.meta`
    #    （全量 484,652 份 = 354s；只做 kline|1d 时 ~31k 份 ≈ 23s）。
    #    `ds_filter`/`fq_filter` 必须先算出来，所以从这里上移。
    plan = raw_plan(refresh=bool(opts.get("refresh_inventory")),
                    datasets=ds_filter, freqs=fq_filter)
    pd = plan_days(plan)
    res = {"units": 0, "rows": 0, "skipped": 0, "failed": [], "raw_only": 0,
           "raw_fuller": 0, "raw_short": 0, "windows": 0, "empty_units": 0,
           "raw_unservable": {},
           "partial_days": sum(len(v["partial"]) for v in pd.values())}
    conflicts = load_conflicts()
    _purge_stale(conflicts, prog, pd)
    seen = {(it.get("dataset"), it.get("freq"), it.get("day")) for it in conflicts["items"]}

    groups = [((k[0], k[1]), v) for k, v in sorted(pd.items())
              if k[0] in ds_filter and (k[0] != "kline" or k[1] in fq_filter)]
    # 归档源数据集（metrics_5m）**不走 REST 链**（ident = `<SYM>.metrics`）⇒ 单独一条物化路径
    _arch = [d for d in ds_filter if d in ARCHIVE_DATASETS]
    if not groups and not _arch:
        log("原始层没有符合筛选条件的可物化单元（REST 链 ident 与归档源数据集都没有）—— 无事可做")
        return res
    if not groups:
        log("原始层没有符合筛选条件的 REST 链 ident（只有归档源数据集要物化）")
    n_days = sum(len(v["raw"]) for _k, v in groups)
    log(f"原始层可重建区：{len(groups)} 组 / {n_days} 个 (日×档) 单元"
        f"（另有 partial 日 {res['partial_days']} 个不进期望集合）")
    if opts.get("dry_run"):
        for (ds, fq), v in groups:
            days = sorted(v["raw"])
            if days:
                log(f"  [dry-run] {ds:14s} {fq or '-':4s} {len(days):5d} 天 "
                    f"{days[0]}..{days[-1]}｜idents {v['idents']}｜窗口 {v['windows']}")
        from_raw_archive(opts, prog, res)              # dry-run 只打印计划，不写
        return res

    done = 0
    t_all = time.time()
    for (ds, fq), v in groups:
        days = sorted(v["raw"])
        if want is not None:
            days = [d for d in days if d in want]
        if not days:
            continue
        # 🔴 幂等口径（2026-10-28 定）：**已有文件但它是基线 ⇒ 仍然要做**。
        #    否则"先跑 --from-lake 再跑 --from-raw"时，raw 版永远升不上来
        #    （基线文件让 `_meta_ok` 为真 ⇒ 被判成"已完成"），可重建性就白丢了。
        todo = [d for d in days
                if opts.get("force") or not _meta_ok(ds, fq, d)
                or (_meta_doc(ds, fq, d) or {}).get("source_kind") != "raw"]
        res["skipped"] += len(days) - len(todo)
        if not todo:
            continue
        g = plan["groups"][f"{ds}|{fq or '-'}"]
        log(f"  ▶ {ds} {fq or '-'}：{len(todo)}/{len(days)} 天待做（idents {v['idents']}）")
        got = _raw_group(stage_con, E, http, ds, fq, g["idents"], set(todo), onboard,
                         delivery, inv, res, conflicts, seen, opts, period, lake_con=con)
        for day, rows, sha, kind in got:
            prog["units"][unit_key((ds, fq, day))] = {
                "rows": rows, "sha256": sha, "source_kind": kind, "at": _now()}
            if kind == "raw":
                res["units"] += 1
                res["rows"] += rows
        done += len(todo)
        save_progress(prog)
        save_conflicts(conflicts)
        if hb is not None:
            hb.beat(done * 100 // max(1, n_days))
        el = time.time() - t_all
        log(f"    {ds} {fq or '-'} 完成：{len(got)} 天｜累计行 {res['rows']:,}｜"
            f"用 {el / 60:.1f}min｜冲突 raw_only {res['raw_only']} / raw_fuller "
            f"{res['raw_fuller']} / raw_short {res['raw_short']}｜"
            f"原始层答不了的日 {len(res['raw_unservable'])}")
    # 归档源数据集（metrics_5m）：REST 链跑完后再物化（两条路互不干扰，失败只影响自己的单元）
    if _arch:
        from_raw_archive(opts, prog, res)
    return res


def _raw_upper_bound(ds: str, fq: str, n_idents: int, period: str, E) -> int:
    """该 (表,档) 上 `n_idents` 只标的**一天最多**能贡献多少行（**上界**，只用于"证明赢不了"）。

    为什么要这条：raw 侧**不是全市场覆盖**（2023 年 5m 只有 ~111 只/天，库内 132 只/天）。
    对这种日子，把 2023 年那 6,500 份宽段文件全解析一遍**结果一定是 raw_short**（保留基线），
    纯属白烧几小时 CPU。判法必须是**可证明的上界**（不是估计）：
      · kline：一个标的一天最多 `bars_per_day(freq)` 根（正本 `加密日更.bars_per_day`）；
      · funding：结算点一天最多 24 个（8h=3 的物理上界取小时级，宁宽不窄）；
      · 统计族（period=1h）：一天最多 24 条。
    `n_idents × 上界 < 旧库该日行数` ⇒ **即使全部标的都满额，也不可能追上库** ⇒ 安全跳过。
    ⚠️ 上界只许**放宽**（取物理最大），不许收紧 —— 收紧就可能跳过一根 raw 本来能赢的日子。
    """
    if ds == "kline":
        try:
            per = int(E.bars_per_day(fq))
        except Exception:                                        # noqa: BLE001
            per = 1440
    elif ds == "funding":
        per = 24
    else:
        per = 24 if (period or "1h") == "1h" else 288
    return max(0, int(n_idents)) * per


def _dedupe_idents(idents: dict, days: set[str]) -> dict:
    r"""**同一标的的多种归档形态只留一个**（2026-10-29，B 方案后必需）。

    为什么（实测，2026-10-29）：一个 (标的×档) 现在可能有 **3 个 ident**：
        `<SYM>.klines.1h`      （REST API 原样 JSON）
        `<SYM>.klines.1h.csv`  （vision 月度档）
        `<SYM>.klines.1h.d.csv`（vision 日度档）
    `raw_plan` 把三者各记一条 ⇒ `_raw_group` 会**对同一 (标的,日) 回放三次**：
      · 落盘按主键去重本身没错，但 `planned`/`served` 的分母被放大 3 倍
        ⇒ `served < planned` ⇒ 整天被判 `raw_half_shard` 退回基线（**永远恢复不出 raw 版**）；
      · 实测 2026-10-21 的 1d：解析 1,059 单元 / 1,050 行，最后落盘 0 行、判 `raw_short`。
    ⇒ 按 `days` 里**该 ident 真正覆盖的天数**选一个（并列时按优先级：JSON > 月档 > 日档，
      因为 JSON 带完整请求参数，回放窗口匹配最准）。

    ⚠️ 只在**本轮要处理的 days** 上比覆盖面 —— 不同形态覆盖的日不同时（历史很常见），
      这个比较天然会选中覆盖更广的那个；覆盖相等才落到优先级，行为可预测。
    """
    # 🔴 2026-10-29（**实测事故**）：分组键必须是「**同一份数据的多种归档形态**」，
    #    不是「同一标的」。`ident.split(".")[0]` 会把 `long_short` 的三个 kind
    #    （`global_account` / `top_account` / `top_position`）误并成一组 ⇒ 每个标的最多留 1 个 kind
    #    ⇒ 原始层 523 只 / 事实层只剩 **254 只**（C16 判 `long_short 10-25 = 48%`）。
    #    正确键 = **去掉归档形态后缀**后的 ident：
    #      `SYM.klines.1h` / `.csv` / `.d.csv`        → 同组（真的只是形态不同）
    #      `SYM.long_short.global_account` / `.top_account` → **不同组**（不同数据）
    def _base_ident(_id: str) -> str:
        if _id.endswith(".d.csv"):
            return _id[:-6]
        if _id.endswith(".csv"):
            return _id[:-4]
        return _id

    by_sym: dict[str, list] = {}
    for ident, files in idents.items():
        cov = {d for f in files if f.get("s") and f.get("e") and not f.get("partial")
               for d in day_list(f["s"], f["e"]) if d in days}
        by_sym.setdefault(_base_ident(ident), []).append((ident, len(cov), files))

    def _prio(ident: str) -> int:
        if ident.endswith(".d.csv"):
            return 2
        if ident.endswith(".csv"):
            return 1
        return 0                      # REST JSON 最优先

    out: dict = {}
    for _sym, cands in by_sym.items():
        if len(cands) == 1:
            out[cands[0][0]] = cands[0][2]
            continue
        best = sorted(cands, key=lambda c: (-c[1], _prio(c[0])))[0]
        out[best[0]] = best[2]
    return out


def _served_empty(pre_n: int) -> bool:
    """`_consume` 返回 0 行时，该 (ident, 日) 是否算**已服务**（= "看过了，确实没有"）。

    🔴 2026-11-10（Lead 批 · **分母语义修正**，不是放宽阈值）：
    分片的 `cover` 是**请求窗口**（月度档 = 整月），但某天**确实可能没有该标的的行**
    （无成交 / 停牌 / 月中上市退市的边界）⇒ 回放"成功、但 0 行"是**正常**，不是缺数据。
    旧口径把它算成 `planned - served` ⇒ `served < planned` ⇒ 整天判 `raw_half_shard`
    ⇒ 保留基线 ⇒ 回填标的在这些天**一行没落**（实测 72 只标的 / 1,493 天，
    例 `AERGOUSDT 1d 2024-09-12..`）。

    判法（**fail-closed 方向**）：
      · `pre_n == 0`  ⇒ 分片对这天**一行都没有** ⇒ **算 served**（我们确实看过了）；
      · `pre_n == -1` ⇒ 取数**没报**原始行数 ⇒ **不算**（未知不等于没有）；
      · `pre_n > 0`   ⇒ 取回了又被 `trim_trailing_zero_bars` 裁光 ⇒ 走"全零量"分支，
                        那条**独立**记 `day_served`（见 `_raw_group` 里的 zero_volume_served）。

    ⚠️ **真半截分片仍能变红**（两条独立的路，都不靠这个函数）：
      ① 载荷物理不全 ⇒ `raw_replay_units` 把它放进 `missing` ⇒ `raw_unservable` ⇒
         **从 `planned` 分母里扣掉**（本来就该扣：它答不了）；
      ② `_consume` **抛错**（取数失败/窗口对不上）⇒ 该 ident 不进 `day_served`
         ⇒ `served < planned` ⇒ 仍判 `raw_half_shard`（自检 ⑭c 守着）。
    """
    return pre_n == 0


def _unservable_on_error(ds: str, fq: str, day: str, ident: str, res: dict) -> None:
    """逐日窄取**抛错** ⇒ 该 (ident, 日) 记入 `raw_unservable`（⇒ 从 `planned` 分母扣掉）。

    🔴 2026-11-10（C3 分母修正 · **第二形态**）：语义与 `_raw_group` 里那条
    "原始层载荷到此为止 ⇒ raw_unservable"（`:1758` 附近）**完全一致** ——
    "这一天这个 ident 答不了"，只是从**逐日降级**这条路进来，原来**只记 `degraded`**
    （人看得到、分母不知道）⇒ `served < planned` ⇒ 整天判 `raw_half_shard` ⇒ 保留基线
    ⇒ 回填标的这些天一行没落。

    实证（2026-11-10）：`AERGOUSDT` 的**月档** `AERGOUSDT.klines.1d.csv` 声称覆盖
    2024-09-01，但载荷端点对不上 ⇒ 逐日窄取抛错 ⇒ 只进 `degraded` ⇒
    2024-09-01 起 37 天被判半截、整月保留基线（`差集诊断 … 差 1 只 AERGOUSDT`）。
    """
    res.setdefault("raw_unservable", {})[unit_key((ds, fq, day))] = ident
    res.setdefault("raw_unservable_idents", set()).add((ds, fq or "", str(day), ident))


def _raw_group(con, E, http, ds: str, fq: str, idents: dict, days: set[str],
               onboard: dict, delivery: dict, inv: dict, res: dict, conflicts: dict,
               seen: set, opts: dict, period: str,
               lake_con=None) -> list[tuple[str, int, str, str]]:
    """一个 (dataset,freq) 组：**上界预筛** → 解析 → 暂存表 → 逐日写文件 + 冲突点名。"""
    spec = DATASETS[ds]
    # —— 上界预筛（2026-10-28：可证明赢不了的日子不解析，省下小时级 CPU）——
    cov_n: dict[str, int] = {}
    for _ident, files in idents.items():
        seen_d = set()
        for f in files:
            if not f.get("s") or not f.get("e") or f.get("partial"):
                continue
            for d in day_list(f["s"], f["e"]):
                if d in days:
                    seen_d.add(d)
        for d in seen_d:
            cov_n[d] = cov_n.get(d, 0) + 1
    ub = _raw_upper_bound(ds, fq, 1, period, E)
    skip: dict[str, tuple[int, int]] = {}
    for d, n in cov_n.items():
        lake = int(inv.get((ds, fq, d)) or 0)
        if lake and n * ub < lake:
            skip[d] = (n * ub, lake)
    if skip:
        days = {d for d in days if d not in skip}
        for d, (u, lake) in sorted(skip.items()):
            detail = (f"raw:crypto REST 链｜**上界预判**：{cov_n[d]} 只标的 × {ub} 行/天 = {u} 行 "
                      f"< 旧库 {lake} 行 ⇒ 即使满额也追不上，**未解析**（省解析）；库内基线保留")
            _add_conf(conflicts, seen, ds, fq, d, "raw_short", None, lake, detail)
        res["raw_short"] += len(skip)
        res["prefilter_skipped"] = res.get("prefilter_skipped", 0) + len(skip)
        _k = sorted(skip)[0]
        log(f"    {ds} {fq or '-'}：**上界预筛**跳过 {len(skip)} 天"
            f"（如 {_k}：{skip[_k][0]} 行上界 < 库 {skip[_k][1]} 行 ⇒ 必为 raw_short）"
            f"⇒ 只解析剩下的 {len(days)} 天")
    if not days:
        con.execute(f"DROP TABLE IF EXISTS _stage_{ds}_{fq or 'x'}")
        return []
    cols = list(spec["cols"])
    stage = f"_stage_{ds}_{fq or 'x'}"
    con.execute(f"CREATE OR REPLACE TABLE {stage} ("
                + ", ".join(f"{c} {t}" for c, t in zip(cols, spec["types"]))
                + ", _day VARCHAR, _wn BIGINT)")           # `_day` 用字符串：VARCHAR→DATE 的
    #                                                       隐式转换不可靠，10 位定长串比大小等价
    day_rows: dict[str, int] = {}
    day_wins: dict[str, set] = {}
    day_planned: dict[str, set] = {}      # 该日**本应**出数的 ident（plan 里窗口覆盖到）
    day_served: dict[str, set] = {}       # 该日**实际**出了数的 ident
    n_win = 0
    multi = any(len(v) > 1 for v in idents.values())
    t0 = time.time()
    for _i_ident, (ident, files) in enumerate(sorted(_dedupe_idents(idents, days).items())):
        # 🔴 2026-10-29（生产就绪轮）：`--symbols` 切片 —— 只处理点名的标的。
        #    为什么需要它：1m 档单天 527 只一次性回放会吃 19.4 GB（红线被打爆两次），
        #    分 6 批（每批 ~90 只）后每批约 3 GB。**这不是改口径**：切片的单元会按
        #    "本批实际处理的标的"重算 `planned/served`，所以 `raw_short` 判定不会因为
        #    "少看了一半标的"而误判 —— 语义是"这次只看这部分"，落地仍按整天覆盖写。
        _sf = (opts or {}).get("symbol_filter")
        if _sf is not None and ident.split(".")[0].upper() not in _sf:
            continue
        # 🔴 2026-10-29（生产就绪轮，**内存红线实测事故**）：回放缓存里存的是**解析后的
        #    完整载荷**（`_Page.obj`），1m 档单天 527 只 × 1440 根 = 76 万条 12 列数组 ⇒
        #    实测单进程 **WS 19.3 GB、系统占用 98.4%**（红线 85%）被 `内存守卫` 抓停。
        #    ⚠️ **不能每个 ident 都清**：`forget` 会连带丢掉 `_files` 的目录索引
        #    ⇒ 下一个 ident 要重扫 400 个日目录 ⇒ 实测单天从 ~2 分钟劣化到 **8 分钟以上**。
        #    ⇒ 折中：**每 `_FORGET_EVERY` 个标的清一次**（37MB/标的 × 50 ≈ 1.9 GB 峰值，
        #      实测整任务稳定在 1.7~2 GB，远低于红线），速度不受影响。
        _FORGET_EVERY = 50
        if _i_ident and _i_ident % _FORGET_EVERY == 0:
            try:
                http.forget()
            except AttributeError:                    # 兼容注入的假客户端（自检用）
                pass
        sym = ident.split(".")[0]
        # 该 ident 在本轮要回放的日（窗口覆盖到、且不是 partial 分片给的那几天）
        # ⚠️ `raw_replay_units` 要的是 **date 对象**（它内部做 `d - runs[-1][-1]` 那类日期运算），
        #    传 "YYYY-MM-DD" 字符串会炸成 `unsupported operand type(s) for -: 'str' and 'str'`
        #    （2026-10-28 实测 529 只标的一次全灭）。
        want_days = sorted({date.fromisoformat(d)
                            for f in files if f.get("s") and f.get("e") and not f.get("partial")
                            for d in day_list(f["s"], f["e"]) if d in days})
        if not want_days:
            continue
        # 🔴 **窗口不自己切**（2026-10-28 实测改）：交给日更链的 `raw_replay_units` ——
        #    它按"原始层真记录过的请求窗口"切段，并把"答不了的日"作为 `missing` 报出来，
        #    而不是让 `_assert_window`/分片用尽在取数中途抛错。
        #    起因：资金费有大量"落层时当日未收线"的分片（实测 `EDENUSDT.funding` 请求
        #    10-22 但最后一页止于 10-21 20:00:00.001）⇒ 按"文件 cover 推窗口"会硬失败，
        #    而按日更链的切法得到的是"这天原始层答不了"这个**可数的事实**。
        try:
            units, missing = E.raw_replay_units(http, ident, want_days)
        except Exception as ex:                                  # noqa: BLE001
            res["failed"].append(f"{ident}：切窗失败 {type(ex).__name__}: {str(ex)[:140]}")
            continue
        for d in missing:
            res["raw_unservable"][unit_key((ds, fq, d.isoformat()))] = str(ident)
            # ⚠️ 与另一处（"载荷到此为止"）一样，平行集合要记全：单值字典会互相覆盖，
            #    而 `planned` 扣减与"账本留痕"（F9）都需要**全部** ident。
            res.setdefault("raw_unservable_idents", set()).add(
                (ds, fq or "", d.isoformat(), str(ident)))
        # 🔴 `planned` 只算**原始层真能答的** ident-日（2026-10-30 第三次同型修正）：
        #    原来在拿到 `raw_replay_units` **之前**就把 `want_days` 全记成 planned ⇒
        #    那些"分片半截/端点对不上、根本答不了"的 ident 也进了分母 ⇒ `served < planned`
        #    ⇒ 整天被判 `raw_half_shard` 退回基线 ⇒ **永远恢复不出 raw 版**。
        #    正确口径：`planned` = `raw_replay_units` **给出的单元覆盖到的** (ident, 日)；
        #    "答不了"的那些已经进 `raw_unservable`（可数、点名），不该再算进 completeness 分母。

        _onb = onboard.get(sym)          # `symbol_meta.onboard_date`（TIMESTAMP；可能 None）
        for _ud, _s2, _e2 in units:
            for _d in _ud:
                if _d.isoformat() in days:
                    # 🔴 2026-11-10（C3 回归修复 / 分母口径）：**上市前不可能有数据 ⇒ 不进 `planned`**。
                    #    现场（实测）：`2024-03-01~04` 的 `planned 81 / served 79`，差的 2 只是
                    #    `MYROUSDT` / `VANRYUSDT`（2024-03 才上市）⇒ 缺口 **2/81 = 2.47% > 2% 门槛**
                    #    ⇒ `decide_kind` 判 `raw_half_shard` ⇒ **整天保留基线** ⇒ 167 只回填标的
                    #    在这些日子**一行都没落** ⇒ C3 从 0 变 276（`AGIXUSDT 1d 2024-03-01..04`）。
                    #    这是**分母错**（不是"证据不够"），与 `raw_unservable` 扣分母同族：
                    #    "答不了"的 ident 已在 `raw_unservable` 点名，不该再算进 completeness 分母；
                    #    同理"那天还没上市"的 ident 也不该算 —— 它本来就不该出数。
                    if _onb is not None and _onb.date() > _d:
                        continue
                    day_planned.setdefault(_d.isoformat(), set()).add(ident)

        def _consume(sel: list, s, e, window_mode: str = "unit") -> int:
            """取一天（或几天）→ 转记录 → 落暂存 → 计数。返回 **取到的行数**。

            抽成闭包的原因（2026-10-30 Lead 要求）：窗口端点对不上时要**逐日降级**，
            降级路径与正常路径必须走**同一段**落盘逻辑，否则两条路会慢慢分叉。
            """
            _pre_n = -1                      # 取回**原始**行数（trim 之前）；-1 = 未知
            try:
                if ds == "kline":
                    # 🔴 F1（Lead 2026-10-30 批）：kline 的 trim 在**本地**做，才知道裁掉了多少 ——
                    #    `_raw_fetch` 是"取数 + trim"一体，拿不到 trim 前的计数。
                    _pre = E._fetch_kline(http, sym, fq, s, e)
                    _pre_n = len(_pre)
                    # 🔴 2026-11-10（Lead 批 C）：**只有真退市的标的才许裁零量尾**。
                    #    `trim_trailing_zero_bars` 的"尾部"是**取数窗口**的尾部，不是标的生命的
                    #    尾部 ⇒ 存续期中间的零成交日（实测 AERGOUSDT 2025-03-28~04-15 共 19 天
                    #    `volume=0`）在"窗口恰以其结尾"时会被误裁 ⇒ 不落盘 ⇒ C3 报洞。
                    #    判不出来 ⇒ False（fail-open 到保留：多留一根可查，少留一根不可恢复）。
                    # 逐日判：**只有窗口最后一天 >= 退市日**才许裁（抽象层级在「日」上）
                    _dd = delivery.get(sym)
                    _win_last = datetime.fromisoformat(sorted(sel)[-1]).date()
                    _allow_trim = bool(_dd is not None and _win_last >= _dd.date())
                    rows, _cut = E.trim_trailing_zero_bars(_pre, fq, allow_trim=_allow_trim)
                    if not _allow_trim:
                        # `zero_tail_kept_reason`：让"本会裁但没裁"**可被审**（不是静默多留）
                        try:
                            _w, _wn = E.trim_trailing_zero_bars(_pre, fq, allow_trim=True)
                            if _wn:
                                res.setdefault("zero_tail_kept", []).append(
                                    {"ident": ident, "would_trim": _wn,
                                     "reason": "窗口尾未达退市日（或退市日未知）⇒ fail-open 保留零量尾"})
                                log(f"    · 零量尾**保留**（窗口尾未达退市日）{ident}：本会裁 {_wn} 根 "
                                    f"⇒ 记 zero_tail_kept")
                        except Exception:                        # noqa: BLE001
                            pass
                else:
                    rows = _raw_fetch(E, http, ds, fq, ident, sym, s, e, onboard, period)
            except CS.CryptoSourceError as ex:
                _m = str(ex)
                # 这里只做**归因分类**（记 `raw_unservable`），**不用它决定走哪条窗口**
                # —— 窗口模式由调用方的 `window_mode` 显式指定（Lead 2026-10-30：靠异常文案分支
                #    是隐患，文案一改就静默失效）。
                if window_mode == "clipped" and "未覆盖" in _m and "窗口起点" in _m:
                    for d in sel:
                        res["raw_unservable"][unit_key((ds, fq, d))] = ident
                        # ⚠️ 单值字典会互相覆盖（同一 (档,日) 的多个 ident 撞同一个 key）
                        # ⇒ 平行集合保留**全部** ident，供 `planned` 精确扣减（F7）。
                        res.setdefault("raw_unservable_idents", set()).add(
                            (ds, fq or "", str(d), ident))
                    log(f"    · {ident} {sel[0]}~{sel[-1]}：原始层载荷到此为止 ⇒ raw_unservable")
                    return -1
                raise
            recs = _mk_recs(ds, fq, sym, ident, rows, set(sel), period)
            if not recs and _pre_n > 0:
                # 🔴 **全零量 = 当天没有可成交的 bar**（`trim_trailing_zero_bars` 正确地裁光）
                #    ⇒ 该 ident 其实**已经"服务"过**（它确实没有数据），**不算缺口**。
                #    证据（2026-10-30 实测）：`1000000BOBUSDT` 10-19 取回 288 根、`volume>0` = **0**，
                #    旧库同日同样 0 行 ⇒ 两边一致。若不这样分：3 只零量会把 **441 只**整天判成半截、
                #    整单元一行不落盘（实测丢 134 只/天 = 221 只的 61%）。
                res.setdefault("zero_volume_served", []).append(
                    {"ident": ident, "keep": sorted(sel), "rows_in": _pre_n})
                log(f"    · 全零量（当天无成交）{ident}：取回 {_pre_n} 根 / trim 后 0 根 "
                    f"⇒ 记为**已服务**（不算缺口）")
                for d in sel:
                    day_rows.setdefault(d, 0)
                    day_wins.setdefault(d, set()).add(f"{sel[0]}~{sel[-1]}")
                    day_served.setdefault(d, set()).add(ident)      # ← 关键
                return 0
            if not recs:
                # 🔴 **不许静默**（Lead 2026-10-30）：`_mk_recs` 返回空时原来只是把 `day_rows`
                #    设成 0 就走 —— 失败数不加、日志不打、账本不记 ⇒ 表现成"失败 0 但 0 行落盘"，
                #    只能靠人工猜。现在逐条记进 `res["empty_recs"]`，并把**取回行的时间戳首末**
                #    与 `keep`（我要的天集合）一起打出来，一眼分清是"取数被截断"还是"过滤掉了"。
                _r0 = rows[0][0] if rows else None
                _r1 = rows[-1][0] if rows else None
                try:
                    _f = lambda ms: CS.ms_to_dt(int(ms)).strftime("%m-%d %H:%M") if ms else "-"
                    _t0, _t1 = _f(_r0), _f(_r1)
                except Exception:                                # noqa: BLE001
                    _t0, _t1 = str(_r0), str(_r1)
                res.setdefault("empty_recs", []).append(
                    {"ident": ident, "window": f"{s}~{e}", "rows": len(rows),
                     "ts_first": _t0, "ts_last": _t1, "keep": sorted(sel),
                     "window_mode": window_mode})
                log(f"    · 取回行但过滤后为空 {ident}：rows={len(rows)} "
                    f"首={_t0} 末={_t1} keep={sorted(sel)} 模式={window_mode}")
                for d in sel:
                    day_rows.setdefault(d, 0)
                    day_wins.setdefault(d, set()).add(f"{sel[0]}~{sel[-1]}")
                # 🔴 2026-11-10（Lead 批 · 分母语义修正）：`pre_n == 0` ⇒ 分片对这天**一行都没有**
                #    ⇒ 记 **served**（"看过了，确实没有"）。不记就会 `served < planned`
                #    ⇒ 整天判 `raw_half_shard` ⇒ 保留基线 ⇒ 回填标的这些天一行没落
                #    （实测 72 只标的 / 1,493 天，例 `AERGOUSDT 1d 2024-09-12..`）。
                #    `pre_n == -1`（取数没报原始行数）**不记** —— fail-closed，未知不等于没有。
                #    判法正本见 `_served_empty()` 的 docstring（含"真半截仍能变红"的两条路）。
                if _served_empty(_pre_n):
                    for d in sel:
                        day_served.setdefault(d, set()).add(ident)
                return 0
            wn = int((e - s).total_seconds())
            _insert_stage(con, stage, cols, recs, wn)
            for d in sel:
                day_wins.setdefault(d, set()).add(f"{sel[0]}~{sel[-1]}")
                day_served.setdefault(d, set()).add(ident)
            for r in recs:
                day_rows[r[-1]] = day_rows.get(r[-1], 0) + 1
            return len(recs)

        for unit_days, s, s_end in units:
            sel = [d.isoformat() for d in unit_days if d.isoformat() in days]
            if not sel:
                continue
            n_win += 1
            # 🔴 请求窗口 = 单元窗口 ∩ **我真正要的天**（2026-10-28 实测修）：
            #    单元窗口可能比"我这轮要的天"宽得多（例：`XRPUSDT.taker_ratio` 的单元是
            #    10-03~10-26，而本轮只要 10-24~10-26）。照单元窗口请求 ⇒ 统计族的覆盖性断言
            #    拿 10-03 当下界，而那份载荷最早只有 10-06 ⇒ 52 条「分页**未覆盖**窗口起点」
            #    假失败（数据其实齐）。取交集后请求窗口 = 我要的那几天，断言与载荷就能对上。
            # 🔴 2026-10-30 D1（Lead 批）：**kline 逐日窄窗口取数**。
            #    实证：同一天同一 ident，`单元原窗口`（10-17~10-22）⇒ `_fetch_kline` 返回 **0 行且不报错**；
            #          `窄窗口`（10-19~10-20）⇒ **288 行**。
            #    ⇒ 宽窗口会落进 `_fetch_*` 的**静默空**（选页/裁剪返回空列表，不抛错）。
            #    所以 kline 一律按 `[d, d+1)` 逐日取；`sel` 的裁天由窄窗口天然满足。
            if ds == "kline" and len(sel) >= 1:
                # 🔴 E1（2026-10-30，Lead 批）：**清掉该 ident 的页缓存**再逐日窄取。
                #    根因假设（待这一步二分）：`_cryptosrc._files_of` 的缓存命中条件是
                #    「缓存扫过的**范围** ⊇ 本次需要的范围」——**不含"页的粒度是否够细"**。
                #    本 run 前面调过 `raw_replay_units(ident, want_days)`（宽扫，until=最末日）
                #    ⇒ 缓存里是**宽页列表** ⇒ 逐日窄请求命中缓存、拿到宽页 ⇒ 选到宽分片 ⇒
                #    裁到 [d, d+1) 后**空** ⇒ 静默 0 行。
                #    ⚠️ 这一行只是**绕开**：生产 `加密日更 --from-raw` 是「宽扫→窄取」的同一顺序
                #    （`_units_for_http` 宽扫填缓存 → `_fetch_kline` 窄取吃缓存），要走缺陷单修共享层。
                try:
                    http._files.pop(ident, None)
                except Exception:                            # noqa: BLE001
                    pass
                _got_any = 0
                for _d in sel:
                    _d0 = datetime.fromisoformat(_d)
                    try:
                        _g = _consume([_d], _d0, _d0 + timedelta(days=1), window_mode="clipped")
                    except CS.CryptoSourceError as _ex:
                        res.setdefault("degraded", []).append(
                            {"ident": ident, "day": _d, "reason": str(_ex)[:120]})
                        # 🔴 2026-11-10（C3 分母修正 · 第二形态）：抛错 ⇒ **这一天这个 ident 答不了**
                        #    ⇒ 必须进 `raw_unservable` 从 `planned` 扣掉。原来只记 `degraded`
                        #    ⇒ 分母不知道 ⇒ `served < planned` ⇒ 整天判 `raw_half_shard` ⇒ 保留基线
                        #    ⇒ 回填标的这些天一行没落（实测 AERGOUSDT 2024-09-01.. 共 37 天）。
                        _unservable_on_error(ds, fq, _d, ident, res)
                        continue
                    if _g > 0:
                        _got_any += _g
                if _got_any == 0:
                    log(f"    · {ident} {sel[0]}~{sel[-1]}：逐日窄窗口仍取到 0 行（已记 empty_recs）")
                continue
            # 🔴 2026-10-30（Lead 定名："为缩小范围造了一个现实中不存在的请求"）：
            #    `s = max(单元起点, 我要的第一天)` 会拼出**原始层从没请求过**的窗口
            #    （BTCUSDT 的分片是 10-17~10-22，sel 从 10-19 起 ⇒ 拼出 10-19~10-22 ⇒
            #     `_assert_window` 正确拒绝 ⇒ 整标 0 行）。
            #    ⇒ **kline 用单元自己的窗口**（端点必能匹配），回读后用 `_mk_recs(..., sel)` 裁天；
            #    **统计族仍用裁过的窗口**（它们有 30 天墙，必须裁）。
            #    窗口模式**显式**决定，不看异常文案。
            if ds == "kline":
                s, e, _wm = s, s_end, "unit"
            else:
                s = max(s, datetime.fromisoformat(sel[0]))
                e = min(s_end, datetime.fromisoformat(sel[-1]) + timedelta(days=1))
                _wm = "clipped"
            if e <= s:
                continue
            try:
                _n_got = _consume(sel, s, e, window_mode=_wm)
                if _n_got == -1:
                    continue                     # 载荷到此为止（已记 raw_unservable）
            except CS.CryptoSourceError as ex:
                _m = str(ex)
                # 🔴 2026-10-30（Lead ①）：`want_days` 不连续（`_cover_window` 尾裁造成的空洞）
                #    会让 `raw_replay_units` 拼出**跨空洞窗口** ⇒ 原始层端点对不上 ⇒ 整标失败
                #    （实测 `BTCUSDT.klines.5m 2026-10-19~2026-10-21：窗口端点对不上`）。
                #    ⇒ **逐日降级**：每天单独问一次 `raw_replay_units(ident, [day])`，
                #    它切出的窗口本来就与分片端点匹配；仍然失败就**逐条记 (ident, day, 原因)**，
                #    **不许只记总数**（否则"降级"会变成新的静默通道：看起来跑完了，其实逐日在失败）。
                if ("窗口端点" in _m or "端点对不上" in _m or "没有能回答本次请求" in _m):
                    n_ok = n_bad = 0
                    # 🔴 实测（2026-10-30）：**不能**逐日去调 `raw_replay_units(ident,[d])` ——
                    #    它的扫描上界 = 那天（`until`），而分片常常存**在后面的日目录**里
                    #    （落层日 ≠ 数据日）⇒ 单日调用看不到分片 ⇒ 逐日全是 0 行。
                    #    ⇒ **宽扫一次、逐日落盘**：一次 `raw_replay_units(ident, 全部 want_days)`
                    #    拿到全部可用窗口，再把每个窗口按天切开单独取数（窗口小 ⇒ 端点必能匹配）。
                    try:
                        _u2, _m2 = E.raw_replay_units(http, ident, sorted(want_days))
                    except Exception:                            # noqa: BLE001
                        _u2 = []
                    for d in sel:
                        day_dt = datetime.fromisoformat(d)
                        u2 = _u2
                        got_d = 0
                        for ud2, s2, e2 in (u2 or []):
                            if day_dt not in ud2:
                                continue
                            a2 = max(s2, day_dt)
                            b2 = min(e2, day_dt + timedelta(days=1))
                            if b2 <= a2:
                                continue
                            try:
                                got_d += max(0, _consume([d], a2, b2,
                                                          window_mode=("unit" if ds == "kline" else "clipped")))
                            except CS.CryptoSourceError as ex3:
                                res.setdefault("degraded", []).append(
                                    {"ident": ident, "day": d, "reason": str(ex3)[:120]})
                                n_bad += 1
                                break
                        if got_d:
                            n_ok += 1
                        else:
                            n_bad += 1
                            res.setdefault("degraded", []).append(
                                {"ident": ident, "day": d, "reason": "逐日降级仍取不到行"})
                    res["degraded_units"] = res.get("degraded_units", 0) + 1
                    log(f"    · {ident} {sel[0]}~{sel[-1]}：窗口端点对不上 ⇒ **逐日降级**"
                        f"（成功 {n_ok} 天 / 失败 {n_bad} 天，已逐个记 (ident,day,原因)）")
                    continue
                res["failed"].append(f"{ident} {sel[0]}~{sel[-1]}：回放失败 {_m[:170]}")
                log(f"    ✗ {ident} {sel[0]}~{sel[-1]}：{_m[:140]}")
                continue
            # 落盘已在 `_consume()` 里完成（正常路径与降级路径共用同一段）
    res["windows"] += n_win
    if res.get("empty_recs"):
        _er = res["empty_recs"]
        res["failed"].append(
            f"{ds} {fq or '-'}：{len(_er)} 个 (ident,窗口) **取回行但过滤后为空**"
            f"（明细在 `empty_recs`，含 rows/首末时间戳/keep/模式）例："
            f"{[x['ident'] for x in _er[:3]]}")
    if res.get("degraded_units"):
        res["failed"].append(
            f"{ds} {fq or '-'}：{res['degraded_units']} 个 ident 走了**逐日降级**"
            f"（明细在 `degraded`，粒度 (ident, day, 原因)）")
    log(f"    {ds} {fq or '-'}：解析 {n_win} 个回放单元 / {sum(day_rows.values()):,} 行，"
        f"{time.time() - t0:.1f}s ⇒ 逐日落盘")

    key = ", ".join(spec["key_cols"])
    out: list[tuple[str, int, str, str]] = []
    for day in sorted(day_rows):
        r_stage = con.execute(f"SELECT count(*) FROM {stage} WHERE _day = '{day}'").fetchone()[0]
        # 同一 (标的,时刻) 可能被"重新取过的宽窗"覆盖到多次 ⇒ 取**最宽窗口**那份
        # （与回放侧 `_match` 优先"更宽/更完整那份"同口径）。
        # 🔴 2026-10-29（生产就绪轮，**内存红线实测事故 ③**）：**该天只有一种 `_wn` 时跳过去重**。
        #    现场：1m 档单天 76 万行，`ROW_NUMBER() OVER (PARTITION BY symbol,ts ORDER BY _wn DESC)`
        #    要对 76 万行做窗口排序 ⇒ 实测单进程 **WS 19.4 GB、系统占用 98.4%**（红线 85%）；
        #    而 `_dedupe_idents()` 已保证"同一标的只留一个 ident"，正常路径下**根本不存在重复键**
        #    ⇒ 这次排序是**纯粹的开销**。
        #    判据不是"猜"：先数该天有几种 `_wn`，**只有一种 ⇒ 数学上不可能有重复键**（同 ident 的
        #    多个单元覆盖不同日，`_wn` 相同只在同一次 `_consume` 内）⇒ 直接读，不排序。
        #    ⚠️ 多于一种时**仍然去重**（保留原口径，安全方向不变）。
        _n_wn = int(con.execute(
            f"SELECT count(DISTINCT _wn) FROM {stage} WHERE _day = '{day}'").fetchone()[0] or 0)
        if _n_wn <= 1:
            q = f"SELECT {', '.join(cols)} FROM {stage} WHERE _day = '{day}'"
            r = r_stage
        else:
            q = (f"SELECT {', '.join(cols)} FROM (SELECT *, ROW_NUMBER() OVER "
                 f"(PARTITION BY {key} ORDER BY _wn DESC) AS _rn FROM {stage} "
                 f"WHERE _day = '{day}') WHERE _rn = 1")
            r = int(con.execute(f"SELECT count(*) FROM ({q})").fetchone()[0])
        if not multi and r_stage != day_rows.get(day, 0):
            res["failed"].append(f"{unit_key((ds, fq, day))}：暂存 {r_stage} 行 ≠ 解析计数 "
                                 f"{day_rows.get(day, 0)} 行")
        if multi and r < r_stage:
            day_wins.setdefault(day, set()).add(f"去重 {r_stage - r} 行（同键取最宽窗口）")
        lake_n = int(inv.get((ds, fq, day)) or 0) or None
        # 🔴 2026-10-29（`--symbols` 切片，1m 分批必需）：切片模式下**基线行数也要按切片算**。
        #    不这样做，切片永远判 `raw_short`（「2 只标的的 raw」当然比「527 只的基线」少）
        #    ⇒ 那批一行都不落盘 ⇒ 分批等于白跑。
        #    口径：查**旧库里该日该档、且只数本批标的**的行数；查不到就退回全库数（安全方向）。
        _sf2 = (opts or {}).get("symbol_filter")
        if _sf2 and lake_con is not None:
            try:
                spec2 = DATASETS[ds]
                cond2 = f"freq='{fq}' AND " if spec2["freq_layer"] else ""
                _ph = ",".join("?" * len(_sf2))
                _n2 = lake_con.execute(
                    # ⚠️ 旧库在本文件里的挂载别名就是 **`crypto`**（`connect_lake` 用
                    #    `lake_attach(con, "crypto", …)`），**不是** `加密重建.py` 里的 `old`
                    #    （那边为了两库同连接才起别名）。写错别名 ⇒ NameError（不是"表不存在"）。
                    f"SELECT count(*) FROM crypto.{ds} WHERE {cond2}"
                    f"CAST({spec2['day_col']} AS DATE)=CAST(? AS DATE) "
                    f"AND symbol IN ({_ph})",
                    [day] + sorted(_sf2)).fetchone()[0]
                if _n2:
                    lake_n = int(_n2)
            except Exception as _e2:                             # noqa: BLE001
                log(f"    ⚠️ 切片基线行数取不到（{type(_e2).__name__}）⇒ 用全库数 {lake_n}")
        wins = sorted(day_wins.get(day) or ())
        detail = (f"raw:crypto REST 链｜窗口 {', '.join(wins[:3])}"
                  f"{'…' if len(wins) > 3 else ''}｜回放单元 {n_win}")
        if multi:
            detail += "｜去重：同键取最宽窗口"
        # 🔴 Lead 2026-10-28 批：`--raw-wins-always` 允许"raw 更少也照写"，
        #    但**必须在 `_meta` 与冲突账本里留痕**（写清这次是以 raw 为准、与基线不同、差多少），
        #    否则就是静默的"用更少的数据覆盖更多"。
        # 🔴 2026-10-29（F7 转绿）：**`planned` 要扣掉 `raw_unservable`** —— 那些 ident
        #    是"原始层载荷到此为止"（分片真的答不了这一天，例：`PREDICTUSDT` 分片首行 09:00
        #    而窗口从 00:00 起）。它们已在 `raw_unservable` 里**点名可数**，不该再算进
        #    completeness 分母 —— 否则 `served < planned` 会把"原始层答不了"误报成
        #    "我们声称更全却没服务"。用 `unit_key()` 比，别手拆字符串（`fq` 空时是 `-`）。
        _uns = {_id for (_ds2, _fq2, _d2, _id)
                in (res.get("raw_unservable_idents") or set())
                if _ds2 == ds and _fq2 == (fq or "") and _d2 == str(day)}
        planned_n = len((day_planned.get(day) or set()) - _uns)
        served_n = len(day_served.get(day) or ())
        # 🔴 诊断日志（Lead 2026-10-30 选 B）：打出 `planned − served` 的 ident 差集，
        #    并给每个 ident 标出它的**覆盖状态**——
        #      `no_cover` = 该 ident 在这个日**没有任何可覆盖窗口**（本来就不该进 planned ⇒ 分母问题）
        #      `cover`    = 它有覆盖窗口却没出数（⇒ 产出问题：`_mk_recs` / `_day` 归属）
        #    一行日志 + 这两列就能把"分母问题"和"产出问题"分开，不用猜。
        _diff = sorted((day_planned.get(day) or set()) - (day_served.get(day) or set()))
        if _diff:
            _no_cover = sum(1 for _i in _diff
                            if not any((f.get("s") and f.get("e")
                                        and f["s"] <= day <= f["e"])
                                       for f in (idents.get(_i) or [])))
            log(f"      · 差集诊断 {ds}/{fq or '-'}/{day}：planned {planned_n} / served "
                f"{served_n}｜差 {len(_diff)} 只（no_cover {_no_cover} / cover "
                f"{len(_diff) - _no_cover}）例：{_diff[:4]}")
        # ── 标的级缺口（Lead 2026-10-29 方案 B）────────────────────────────
        # 🔴 为什么要单独算：`planned == served` 只证"计划中的 ident 都出数"，
        #    **不证"旧库的标的都在"**（分片不可用的 ident 压根进不了 planned）。
        _lake_syms = {x[0] for x in (lake_con or con).execute(
            f"SELECT DISTINCT symbol FROM {ds} WHERE " +
            (("freq = ? AND " if spec["freq_layer"] else "") +
             f"{spec['day_col']} >= TIMESTAMP '{day} 00:00:00' AND "
             f"{spec['day_col']} < TIMESTAMP '{day} 00:00:00'::TIMESTAMP + INTERVAL 1 DAY"),
            ([fq] if spec["freq_layer"] else [])).fetchall()}
        _raw_syms = {x[0] for x in con.execute(
            f"SELECT DISTINCT symbol FROM {stage} WHERE _day = '{day}'").fetchall()}
        _missing = sorted(_lake_syms - _raw_syms)
        _frozen = day >= baseline_frozen_from()
        kind, write_raw, reason = decide_kind(
            planned=planned_n, served=served_n, rows=r, lake_rows=lake_n,
            raw_wins_always=bool(opts.get("raw_wins_always")),
            gap=len(_missing), frozen=_frozen)
        if _missing:
            _reasons = symbol_gap_reasons(ds, fq, day, _missing)
            detail += (f"｜**标的级缺口 {len(_missing)} 只**"
                       f"（旧库该日 {len(_lake_syms)} / raw 版 {len(_raw_syms)}）"
                       f"{'，**基线冻结日** ⇒ 仍以 raw 为准但申报缺口' if _frozen else ''}")
        if kind == "raw_half_shard":
            # 半截分片：账本必须点名（进 `source_conflicts.json` 与 `day_source`）
            detail += (f"｜**半截分片** {reason}｜窗口 {', '.join(sorted(day_wins.get(day) or ())[:2])}"
                       f"（分片落层 UTC 日 ≤ 覆盖末日 ⇒ 载荷物理不全，DEF-20261024-03）")
        elif kind == "raw_short" and write_raw:
            detail += (f"｜⚠️ --raw-wins-always 生效：raw {r} 行 < 旧库基线 {lake_n} 行"
                       f"（差 {r - lake_n}），本次**仍以 raw 为准**，与基线不同")
        dest = fact_path(ds, fq, day)
        if write_raw:
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_suffix(".parquet.tmp")
            # 🔴 2026-10-29（`--symbols` 分批**合并写**）：切片模式下，已有文件里
            #    **本批之外**的标的必须先保留，否则每一批都会把前几批覆盖掉
            #    （实测事故：2 只标的的单批把 527 只的文件覆盖成 2 只）。
            #    `read_parquet(...)` 是**流式**扫描（不死读进内存），所以合并本身不增加峰值。
            #    `UNION ALL BY NAME` 按列名对齐 —— 事实层列契约是固定的，这么写比按位置更稳。
            _sf3 = (opts or {}).get("symbol_filter")
            _n_keep = 0
            if _sf3 and dest.is_file():
                _ph3 = ",".join(f"'{s}'" for s in sorted(_sf3))
                _q_src = (f"SELECT * FROM read_parquet('{_q(dest)}') "
                          f"WHERE symbol NOT IN ({_ph3}) UNION ALL BY NAME {q}")
                # 🔴 合并写时**期望行数必须加上"保留的旧行数"**（2026-10-29 实测）：
                #    否则下面的 `COPY 写 N ≠ 暂存 M` 校验会**假红**（实测差 10,080 行 =
                #    旧文件里 7 只不在本批的标的）。校验本身是对的（它抓住了这一层），
                #    错的是"期望值没算全"。
                _n_keep = int(con.execute(
                    f"SELECT count(*) FROM read_parquet('{_q(dest)}') "
                    f"WHERE symbol NOT IN ({_ph3})").fetchone()[0] or 0)
                log(f"    ↻ {unit_key((ds, fq, day))}：合并写（保留旧文件 {_n_keep:,} 行 + "
                    f"本批 {r:,} 行）")
                # 🔴🔴 2026-11-10（B10 退市回填，实测抓到的**假绿**）：
                #    合并写把"旧行"留在文件里，但上面 `decide_kind(...)` 算 `kind` 时
                #    是按"**本批 raw 是否覆盖全市场**"判的 ⇒ 会给出
                #    `source_kind='raw'` / `rebuildable=True`，而文件里 {_n_keep} 行
                #    **根本没有原始字节可重放**（它们来自冻结旧库的存量基线）。
                #    这正是设计里最忌讳的「把基线说成可重建」（方案 §6 债 7）——
                #    `_meta` 一错，`C15` 就按 `rebuildable=True` 走严格 `==`，
                #    而灾备"从原始层重建"会**丢掉这批旧行且没人知道**。
                #    修法：只要真的合并了旧行、且旧单元的 source_kind 不是 raw
                #    ⇒ **整单元降级记 `lake_baseline`**（保守、如实），判词写清原因。
                # ⚠️ **无条件降级**（不是"旧单元非 raw 才降级"）：保留的那部分到底是不是
                #    从 raw 来的，**事后无法证明**（旧 meta 可能就是上一轮被错标的 raw）。
                #    这里的取舍 = 宁可保守（不声称可重建）也不假绿 —— 与"把基线说成可重建"
                #    相比，保守的代价只是 `--verify` 多查一遍，代价方向是对的。
                _prev_kind = str((_meta_doc(ds, fq, day) or {}).get("source_kind") or "lake_baseline")
                if True:
                    kind = "lake_baseline"
                    detail += (f"｜🔴 **合并写降级**：保留的 {_n_keep:,} 行原属 "
                               f"`{_prev_kind}`（无原始字节可重放）⇒ 整单元按 "
                               f"`lake_baseline`/`rebuildable=False` 记，"
                               f"**上面「以 raw 为准」的说法不成立**；"
                               f"本次只新增 {r:,} 行（vision 归档回填）")
            else:
                _q_src = q
            sql = (f"COPY ({_q_src} ORDER BY {spec['order_by']}) TO '{_q(tmp)}' "
                   f"(FORMAT parquet, COMPRESSION zstd)")
            try:
                row = con.execute(sql).fetchone()
                n_copy = int(row[0]) if row else None
                os.replace(tmp, dest)
            except Exception as e:                               # noqa: BLE001
                _safe_unlink(tmp)
                res["failed"].append(f"{unit_key((ds, fq, day))}：写盘失败 "
                                     f"{type(e).__name__}: {str(e).splitlines()[0][:160]}")
                continue
            # ⚠️ 合并写时 `n_copy` 含"保留的旧行数"（`_n_keep`），期望值必须同步加。
            _r_expect = r + _n_keep
            if n_copy is not None and n_copy != _r_expect:
                res["failed"].append(f"{unit_key((ds, fq, day))}：COPY 写 {n_copy} 行 ≠ "
                                     f"期望 {_r_expect} 行（暂存 {r} + 保留 {_n_keep}）")
            err: list[str] = []
            # 🔴 2026-11-10（B10）：**合并写过的单元一律记 `lake_baseline`**。
            #    原来这里写死 `source_kind="raw"` ⇒ 只要走过一次 `--symbols` 合并，
            #    单元就被标成"整份可从 raw 重建"，而文件里保留下来的旧行**没有原始字节**
            #    ⇒ `rebuildable=True` 是假绿（灾备按它做，会丢掉那批行且没人知道）。
            #    保守方向 = 宁可少声称可重建。
            n, sha = _write_unit_meta(
                ds, fq, day,
                source_kind=("lake_baseline" if _n_keep else "raw"),
                source_detail=detail, rows_expected=_r_expect, err=err,
                # DEF-20261111-16：合并写的两个实数落结构化字段（判据 F5 靠它做精确算术）
                rows_baseline=(_n_keep if _n_keep else None),
                rows_added=(r if _n_keep else None))
            res["failed"].extend(err)
            if r == 0:
                res["empty_units"] += 1
            if kind == "raw_half_shard":
                res["raw_half_shard"] = res.get("raw_half_shard", 0) + 1
                _add_conf(conflicts, seen, ds, fq, day, "raw_half_shard",
                          r, int(lake_n or 0), detail,
                          planned=planned_n, served=served_n)
            elif kind == "raw_only":
                res["raw_only"] += 1
                _add_conf(conflicts, seen, ds, fq, day, "raw_only", r, 0, detail)
            elif kind == "raw_fuller":
                res["raw_fuller"] += 1
                _add_conf(conflicts, seen, ds, fq, day, "raw_fuller", r, lake_n, detail,
                          planned=planned_n, served=served_n,
                          minus_symbols=(len(_missing) if _missing else 0),
                          gap_reason=(_reasons if _missing else None),
                          lake_frozen_day=(True if (_missing and _frozen) else None))
            elif kind is None:
                # r == lake_n ⇒ **无差异**：把该单元的历史条目清掉。
                # （口径修正/载荷补齐后，昨天记的 raw_short 今天可能已经不成立；
                #   不清就会留下"账本说 raw_short、事实层却是 raw"的自相矛盾 —— V7 会当场抓出来）
                _drop_conf(conflicts, seen, ds, fq, day)
            out.append((day, n, sha, "raw"))
        else:
            # 保留基线：**不写 raw 版**（不许用不完整/更少的数据覆盖更多），但必须逐条点名
            if kind == "raw_half_shard":
                res["raw_half_shard"] = res.get("raw_half_shard", 0) + 1
                _add_conf(conflicts, seen, ds, fq, day, "raw_half_shard",
                          r, int(lake_n or 0), detail + "｜库内基线保留",
                          planned=planned_n, served=served_n)
            else:
                res["raw_short"] += 1
                _add_conf(conflicts, seen, ds, fq, day, "raw_short", r, lake_n,
                          detail + "｜库内基线保留（raw 侧结构不全：REST 窗口只覆盖部分标的，"
                                   "其余来自归档 CSV 通道）")
            doc = _meta_doc(ds, fq, day)
            if doc is not None:
                out.append((day, int(doc.get("rows") or 0), str(doc.get("sha256") or ""),
                            str(doc.get("source_kind") or "")))
    # 🔴 2026-10-29（F9 转绿）：**"原始层答不了"的日也必须逐条进账本**。
    #    实测：`kline/5m` 的 `2026-10-13/14/15` 重做时「解析 0 个回放单元 / 0 行」，
    #    这些日**根本不进 `day_rows`** ⇒ 落盘循环一轮都不跑 ⇒ 账本没条目、`_meta` 也不动，
    #    而 `emit_day_source` 按 `_raw_covered`（原始层有分片）判 `raw_short` ⇒ **两边对不上**（F9 红）。
    #    这些 ident 的错误已经在 `raw_unservable` 里点名可数，这里只是**让账本也留痕**。
    for (_ds3, _fq3, _d3, _id3) in sorted(res.get("raw_unservable_idents") or set()):
        if _ds3 != ds or _fq3 != (fq or "") or _d3 in day_rows:
            continue
        _add_conf(conflicts, seen, ds, fq, _d3, "raw_short", 0, None,
                  f"原始层载荷到此为止（{_id3} 等）⇒ 解析 0 行、**保留基线**")
    con.execute(f"DROP TABLE IF EXISTS {stage}")
    return out



#: 基线冻结日（旧库停写的那几天，`_state\加密事实层_基线冻结.json` 可覆盖）。
#: 为什么要它（Lead 2026-10-29 批）：冻结日旧库**本身就不完整**（实测 10-27 旧库只入 7~8 只，
#: 而 raw 版有 247~303 只）⇒ **不能拿它的标的集合当完整性基准**，否则会"为了 2 只标的
#: 扔掉另外 245~295 只的 47 万行真数据"—— 那正是「不许用更少的数据覆盖更多」的反面。
FROZEN_DAYS_PATH: Path = STATE_DIR / "加密事实层_基线冻结.json"


def baseline_frozen_from() -> str:
    """冻结起始日（ISO 日期串）；配置文件缺失时退回内置值（2026-10-27 旧库 19:44 停写）。"""
    try:
        d = json.loads(FROZEN_DAYS_PATH.read_text(encoding="utf-8"))
        v = str(d.get("frozen_from") or "")
        if v:
            return v
    except Exception:                                            # noqa: BLE001
        pass
    return "2026-10-27"


def symbol_gap_reasons(ds: str, fq: str, day: str, missing: list[str]) -> list[dict]:
    """给每个「旧库有、raw 版没有」的标的**归因**（`gap_reason` 的结构化证据）。

    返回 `[{"symbol","reason","evidence"}]`，`reason` 三选一（枚举，不许写人话）：
      · `no_shard`   —— 原始层该日（及其次日目录）**没有**这个标的的分片
      · `partial`    —— 有分片但 `.meta.partial = true`（落层时当日未收线/分页半途失败）
      · `no_cover`   —— 有分片、但 `_cover_window()` 为空（落层 UTC 日 ≤ 覆盖末日 ⇒ 半截，
                        `DEF-20261024-03`），**或**覆盖窗口不包含该日
    `evidence` = 该分片的**绝对路径**（判据 F10 会 `Path(...).exists()` 复核 —— 两年后也能验）。
    """
    from pathlib import Path as _P
    from 路径 import RAW_ROOT as _RAW_ROOT
    RAW = _RAW_ROOT / "crypto"                    # 盘符唯一来源 = 路径.py（门禁 D1）
    out = []
    for sym in missing[:400]:                     # 极端日子的上限保护（正常 <100）
        cand = []
        for dd in (RAW / day, RAW / (_iso_add_day(day, 1))):
            if dd.exists():
                pat = f"{sym}.klines.{fq}.gz" if ds == "kline" else f"{sym}.{_ident_tail(ds)}*.gz"
                cand += [f for f in dd.glob(pat) if ".csv" not in f.name]
        if not cand:
            out.append({"symbol": sym, "reason": "no_shard", "evidence": str(RAW / day / f"{sym}*")})
            continue
        best = None
        for f in cand:
            mp = f.with_name(f.name + ".meta")
            meta = {}
            try:
                meta = json.loads(mp.read_bytes().decode("utf-8"))
            except Exception:                                    # noqa: BLE001
                pass
            if meta.get("partial"):
                best = best or {"symbol": sym, "reason": "partial", "evidence": str(mp)}
                continue
            w = _cover_window(meta)
            if w is not None and w[0] <= day <= w[1]:
                # 🔴 2026-10-29：**有完整分片却说取不到** —— 归因不到通道侧（是产出问题）。
                #    这里必须**仍然出一条**：原来用 `break` 跳出 `for`，而 Python 的
                #    `break` 会**跳过 `for...else` 的 `else`** ⇒ 该标的直接消失
                #    ⇒ 返回列表比入参短 ⇒ 账本 `gap_reason` 条数不足 ⇒ F10 判红
                #    （实测 `taker_ratio/2026-10-21`：minus_symbols=3 但 gap_reason=[]）。
                best = best or {"symbol": sym, "reason": "no_cover", "evidence": str(mp)}
                break
            best = best or {"symbol": sym, "reason": "no_cover", "evidence": str(mp)}
        # ⚠️ 无条件 append：**每个入参标的必有一条归因**（长度恒等于 `missing`）。
        out.append(best or {"symbol": sym, "reason": "no_cover", "evidence": str(cand[0])})
    return out


def _iso_add_day(day: str, n: int) -> str:
    from datetime import date as _d, timedelta as _td
    return (_d.fromisoformat(day) + _td(days=n)).isoformat()


def _ident_tail(ds: str) -> str:
    return {"funding": "funding", "open_interest": "open_interest",
            "taker_ratio": "taker_ratio", "long_short": "long_short",
            "metrics_5m": "metrics"}.get(ds, ds)


#: **缺口占比门槛**（Lead 2026-10-30 拍板）。依据是实测分布，不是拍的：
#:   · A 类（5m/1m/4h/8h/1h/30m 的 `served<planned`）缺 **0.3%~1.3%**
#:   · B 类（真半截，`taker_ratio 10-21~23`）缺 **62.5%~78%**
#:   ⇒ 中间空档 1.3%~62.5%，取 **2%** 有 0.7pp 余量、离 B 类极远 ⇒ **对门槛值不敏感**。
#: ⚠️ 历史教训：这个门槛在 2026-10-30 早些时候曾被**撤回**，因为当时输入是**假缺口**
#:    （3 只全零量标的把 441 只整天否掉）。F1 修好"零量算已服务"之后，输入才是真缺口，
#:    门槛才有意义。**驳回的是那个数字的输入，不是门槛这个方案。**
HALF_SHARD_MISSING_RATIO = 0.02


def decide_kind(*, planned: int, served: int, rows: int, lake_rows: int | None,
                raw_wins_always: bool, gap: int = 0, frozen: bool = False,
                missing_ratio: float | None = None
                ) -> tuple[str | None, bool, str]:
    """写盘决策（纯函数）。

    参数
    ----
    planned / served : 该 (档,日) **原始层真能答的** ident 数 / **实际出数的** ident 数
                       （`planned` 只含 `raw_replay_units` 给出单元的 ident —— 分母口径见
                       `_raw_group` 里那段注释：「不是证据不够，是分母错了」）
    rows / lake_rows : 回放的原始行数 / 旧库该日行数
    gap / frozen     : 「旧库有、raw 版没有」的标的数 / 该日是否在基线冻结日之后
    **missing_ratio** : 缺口占比 `(planned - served) / planned`。
                        **必须由调用方传**（写进签名，不藏在上层计算里 —— Lead 2026-10-30 要求：
                        "否则下一个人看到的仍是一个布尔判断，不知道门槛在哪"）。
                        `None` 时按 `planned/served` 现算。

    门槛（`HALF_SHARD_MISSING_RATIO = 0.02`）
    ----------------------------------------
    缺口 ≤ 2% ⇒ **仍写 raw 版**，但缺口必须由 `F10` 强制申报（`minus_symbols` + 结构化 `gap_reason`）；
    缺口 > 2% ⇒ 判 `raw_half_shard`、**保留基线**，并且**必须登记 `needs_refetch`**

    ⚠️ **本门槛的实际适用范围比名字窄得多**（2026-10-30 源码级复核，别误读）：
    「上界预筛」在**回放之前**就会把 `可用 ident 数 × 每日物理最大行数 < 旧库行数` 的日子判成
    `raw_short`（保留基线）并**跳过解析** —— 而 `ub` 取的是**每日物理最大行数**，
    所以对统计族（`ub=24` 精确）这条等价于 **「ident 数 < 基线 ident 数」**。
    ⇒ **只要少 1 只标的，预筛就命中，本门槛永远够不着。**
    ⇒ 因此本门槛只能救一种日子：**ident 数 ≥ 基线、但个别 ident 出不了行**（例如原始层有半截分片）。
    两个判据的分工：**预筛守"行数不许更少"**（核心边界），**本门槛管"能赢时 ident 缺口可接受到几 %"**。
    （源侧 30 天窗口内可重取 —— 不许只写一句"保留基线"了事）。
    """
    """**一天的写盘决策**（纯函数，`--self-test` 直接测，能变红）。

    返回 `(conflict_kind | None, write_raw, reason)`。

    🔴 为什么"不完整"必须优先于"行数比较"（2026-10-29，Lead 批，事故级）：
      `raw_fuller` 的语义是"**raw 比旧库更全**"。可它原来是拿**总行数**比出来的 ——
      一个只回放出 198/528 只标的的单元，因为每只标的的根数够多，总行数照样能超过旧库
      （实测 15m/2026-10-21：19,008 行 > 旧库 9,266 行），于是被判 `raw_fuller`、
      `rebuildable=true`，**替换掉了**旧库里那 96 只标的的数据（A1b 的 69,387 行里绝大头
      就是这么丢的）。"多出"如果建立在"缺了别人"之上，那个"多"是假的。

    判定顺序：
      ① `served < planned` ⇒ `raw_half_shard`。有基线 ⇒ **保留基线**（write_raw=False）；
         无基线 ⇒ 写（没东西可丢），但标签仍是 `raw_half_shard`（不许冒称 complete）。
      ② `lake_rows is None` ⇒ `raw_only`（旧库压根没这个单元）。
      ③ `rows > lake_rows` ⇒ `raw_fuller`。
      ④ `rows == lake_rows` ⇒ 无差异（`None`）。
      ⑤ `rows < lake_rows` ⇒ `raw_short`，保留基线（除非 `--raw-wins-always`）。
    """
    if planned > 0 and served < planned:
        _miss = planned - served
        _ratio = (missing_ratio if missing_ratio is not None else _miss / planned)
        why = (f"回放不完整：计划 {planned} 只 / 实际出数 {served} 只"
               f"（缺 {_miss}，占 {_ratio * 100:.2f}%）")
        if _ratio <= HALF_SHARD_MISSING_RATIO:
            # 缺口小 ⇒ 写 raw 版，但**必须申报**（F10 会强制 `minus_symbols` + `gap_reason`）
            why += (f"｜缺口 ≤ 门槛 {HALF_SHARD_MISSING_RATIO * 100:.0f}% ⇒ **写 raw 版 + 申报缺口**")
        elif lake_rows is None:
            return "raw_half_shard", True, why + "；无基线可保留 ⇒ 写 raw 版但仍标半截"
        else:
            return "raw_half_shard", False, (
                why + "｜缺口 > 门槛 ⇒ **保留基线**；需登记 `needs_refetch`"
                      "（源侧 30 天内可重取，别只写『保留基线』了事）")
    # 🔴 **Lead 2026-10-29 拍板方案 C：`gap` 只申报、不翻转。**
    #    曾经（方案 B）这里写成 `gap > 0 且非冻结日 ⇒ raw_half_shard`，实施时把 10-19~26
    #    全档重跑，导致 **40 个单元**被判半截、A1 正差从 607,690 掉到 68,667
    #    （弃用了 raw 明显更全的真数据）。回退理由（Lead 原话）：
    #    **607,690 已与 A1 实测 607,721 闭合（差 31 精确解释）= 验证过的稳定态；
    #    此刻正确的动作是回到已验证状态，不是再试一次。**
    #    今后的取舍应基于「缺口占比」分布（`missing_syms/raw_syms`），不是拍一个绝对 delta 门槛；
    #    在拿到分布表之前，`gap` 只做**申报**（`minus_symbols` / `gap_reason` / `lake_frozen_day`），
    #    由判据 F10 强制其"已申报且可复核"，**不改变写盘决策**。

    if lake_rows is None:
        return "raw_only", True, "旧库无此单元"
    if rows > lake_rows:
        return "raw_fuller", True, f"raw {rows} 行 > 旧库 {lake_rows} 行"
    if rows == lake_rows:
        return None, True, "与旧库等行"
    if raw_wins_always:
        return "raw_short", True, f"raw {rows} 行 < 旧库 {lake_rows} 行，--raw-wins-always 生效"
    return "raw_short", False, f"raw {rows} 行 < 旧库 {lake_rows} 行 ⇒ 保留基线"


def _add_conf(conflicts: dict, seen: set, ds: str, fq: str, day: str, kind: str,
              rr: int, lr: int, detail: str,
              planned: int | None = None, served: int | None = None,
              minus_symbols: int | None = None, gap_reason: list | None = None,
              lake_frozen_day: bool | None = None) -> None:
    k = (ds, fq, day)
    if k in seen:
        conflicts["items"] = [it for it in conflicts["items"]
                              if (it.get("dataset"), it.get("freq"), it.get("day")) != k]
    seen.add(k)
    conflicts["items"].append({                       # `rr=None` = 上界预判（未解析，差额不可测）
        "dataset": ds, "freq": fq, "day": day, "kind": kind,
        "raw_rows": (None if rr is None else int(rr)), "lake_rows": int(lr),
        "delta": (None if rr is None else int(rr) - int(lr)),
        # `planned`/`served`：判据 F7 判「raw_fuller 必须有完整性证据」的依据 ——
        # 缺这两个数的 raw_fuller 就是"断言更全却拿不出证据"（修复前的条目正是这样）。
        **({"planned": int(planned), "served": int(served)}
           if planned is not None and served is not None else {}),
        # 标的级缺口（方案 B）：判据 F10 靠这三项复核，**不允许只写人话**
        **({"minus_symbols": int(minus_symbols)} if minus_symbols is not None else {}),
        **({"gap_reason": gap_reason} if gap_reason is not None else {}),
        **({"lake_frozen_day": bool(lake_frozen_day)}
           if lake_frozen_day is not None else {}),
        "detail": detail})
    conflicts["items"].sort(key=lambda it: (it["dataset"], it["freq"] or "", it["day"]))


def _drop_conf(conflicts: dict, seen: set, ds: str, fq: str, day: str) -> None:
    """删掉某 (dataset,freq,day) 的差异条目（该单元已经不构成差异了）。"""
    k = (ds, fq, day)
    if k not in seen:
        return
    conflicts["items"] = [it for it in conflicts["items"]
                          if (it.get("dataset"), it.get("freq"), it.get("day")) != k]
    seen.discard(k)


def _mk_recs(ds: str, fq: str, sym: str, ident: str, rows: list, keep: set,
             period: str) -> list[tuple]:
    """回放行 → 事实层行（**列序与 `DATASETS[ds]['cols']` 逐列一致**，末尾追加 `_day`/`_wn`）。

    `_wn` = 该窗口的宽度（秒）：同一 (标的,时刻) 被多份覆盖时用它挑**最宽**那份
    （与回放侧 `_match` 优先"更宽/更完整那份"同口径）。
    """
    kind = ident.split(".", 2)[2] if ds == "long_short" and ident.count(".") >= 2 else ""
    out = []
    for r in rows:
        d = r[0].date().isoformat() if hasattr(r[0], "date") else str(r[0])[:10]
        if d not in keep:
            continue
        if ds == "kline":
            rec = (sym, fq) + tuple(r) + ("binance", d)
        elif ds == "funding":
            rec = (sym,) + tuple(r) + ("binance", d)
        elif ds == "long_short":
            rec = (sym, kind, period) + tuple(r) + ("binance", d)
        else:                                     # open_interest / taker_ratio
            rec = (sym, period) + tuple(r) + ("binance", d)
        out.append(rec)
    return out


def _insert_stage(con, stage: str, cols: list[str], recs: list[tuple], wn: int) -> None:
    """批量入暂存表（**一次 `INSERT ... SELECT`**；`executemany` 是全项目禁用项）。"""
    import pandas as pd
    df = pd.DataFrame([tuple(r) + (wn,) for r in recs], columns=list(cols) + ["_day", "_wn"])
    con.register("_stage_df", df)
    try:
        con.execute(f"INSERT INTO {stage} SELECT * FROM _stage_df")
    finally:
        con.unregister("_stage_df")


def _raw_fetch(E, http, ds: str, fq: str, ident: str, sym: str, s, e,
               onboard: dict, period: str) -> list:
    """复用日更链的取数原语（**同一份实现**）；kline 另过 `trim_trailing_zero_bars`。"""
    if ds == "kline":
        rows = E._fetch_kline(http, sym, fq, s, e)
        rows, _n = E.trim_trailing_zero_bars(rows, fq)
        return rows
    if ds == "funding":
        return E._fetch_funding(http, sym, s, e)
    kind = ident.split(".", 2)[2] if (ds == "long_short" and ident.count(".") >= 2) else ""
    ob = onboard.get(sym)
    # 🔴 必须 `strftime` 不能用 `isoformat()`：`isoformat()` 给 'YYYY-MM-DDTHH:MM:SS'（带 T），
    # 而 `_cryptosrc.dt_to_ms(str)` 只认 'YYYY-MM-DD HH:MM:SS' ⇒ 统计族一进来就
    # `ValueError: time data '2025-09-17T15:45:00' does not match format`（2026-10-28 实测，
    # long_short 组把整轮打崩）。这是 `onboard_date` 走 str 通道带来的坑。
    return E._fetch_stats(http, ds, kind, sym, s, e,
                          not_before=(ob.strftime("%Y-%m-%d %H:%M:%S")
                                      if ob is not None else None))


# ---------------------------------------------------------------- --plan / 期望清单

def build_inventory(con, opts: dict) -> dict:
    """P2.0「定版」：把**冻结时刻**的旧库单元清单 + raw 可覆盖日写成期望清单。

    ⚠️ 改这个文件 = 改判据（F2 的期望集合来自它）⇒ 必须走评审，不许为了让判据变绿去动它。
    """
    inv = lake_inventory(con)
    plan = raw_plan(refresh=bool(opts.get("refresh_inventory")))
    pd = plan_days(plan)
    lake_days: dict[tuple[str, str], set] = {}
    lake_rows: dict[tuple[str, str], int] = {}
    for (ds, fq, day), n in inv.items():
        lake_days.setdefault((ds, fq), set()).add(day)
        lake_rows[(ds, fq)] = lake_rows.get((ds, fq), 0) + n
    keys = sorted(set(lake_days) | set(pd))
    groups = []
    for key in keys:
        ds, fq = key
        ld = lake_days.get(key, set())
        rv = pd.get(key, {"raw": set(), "partial": set(), "windows": 0, "idents": 0})
        groups.append({
            "dataset": ds, "freq": fq,
            # 逐单元旧库行数：判据 F8（「raw 单元不许比旧库少」）要它，免得判据去连库
            "lake_rows_by_day": {d: int(inv[(ds, fq, d)]) for d in ld},
            "lake_days": sorted(ld), "lake_rows": lake_rows.get(key, 0),
            "raw_days": sorted(rv["raw"]), "partial_days": sorted(rv["partial"]),
            "expected_days": sorted(ld | rv["raw"]),
            "raw_overlap": len(ld & rv["raw"]), "raw_only": len(rv["raw"] - ld),
            "lake_only": len(ld - rv["raw"]), "idents": rv["idents"],
            "windows": rv["windows"],
        })
    doc = {
        "schema": 1, "tool": TOOL_VERSION, "generated_at": _now(),
        "version": time.strftime("%Y%m%d-%H%M%S"),
        "note": ("P2.0 定版快照：旧库 (dataset×freq×day) 清单 + 原始层 REST 链可覆盖日。"
                 "事实层 F2『天数连续』以本文件 expected_days 为期望集合 —— 改它 = 改判据。"
                 "raw_days 由原始层 .meta 的**覆盖窗口**推导（宽段请求会覆盖远超日目录数的"
                 "天数），**不是** raw 日目录数；partial_days 不进期望集合（见脚本边界 5）。"),
        "lake": {"units": len(inv), "rows": sum(inv.values())},
        "rawplan": {"files": plan.get("files"), "stamp": plan.get("stamp")},
        "groups": groups,
    }
    atomic_write_json(INVENTORY_PATH, doc)
    log(f"期望清单 → {INVENTORY_PATH}")
    for g in groups:
        log(f"  {g['dataset']:14s} {g['freq'] or '-':4s} 旧库 {len(g['lake_days']):5d} 天 / "
            f"{g['lake_rows']:>13,} 行｜raw 覆盖 {len(g['raw_days']):5d}（重叠 "
            f"{g['raw_overlap']:5d} / raw独有 {g['raw_only']:5d}）｜仅基线 "
            f"{g['lake_only']:5d}｜partial {len(g['partial_days']):3d}")
    return doc


# ---------------------------------------------------------------- --verify

def _iter_units() -> list[Unit]:
    """扫描事实层现有单元（**按月目录显式列举**，不用 `*.parquet` glob —— 已知陷阱 2）。"""
    out: list[Unit] = []
    for ds, spec in DATASETS.items():
        roots = ([fact_dir(ds, fq) for fq in FREQS] if spec["freq_layer"] else [fact_dir(ds, "")])
        for r in roots:
            if not r.is_dir():
                continue
            fq = r.name if spec["freq_layer"] else ""
            for mdir in sorted(p for p in r.iterdir() if p.is_dir() and not p.name.startswith("_")):
                if len(mdir.name) != 7 or mdir.name[4] != "-":
                    out.append((ds, fq, f"__坏月目录__{mdir.name}"))
                    continue
                for f in sorted(mdir.iterdir()):
                    if f.name.endswith(".parquet.tmp") or not f.name.endswith(".parquet"):
                        continue
                    out.append((ds, fq, f.name[:-len(".parquet")]))
    return out


def _read_meta_sha(ds: str, fq: str, day: str) -> str:
    doc = _meta_doc(ds, fq, day) or {}
    return str(doc.get("sha256") or "")


def _read_meta_rows(ds: str, fq: str, day: str) -> int | None:
    doc = _meta_doc(ds, fq, day) or {}
    v = doc.get("rows")
    return int(v) if isinstance(v, int) else None


def verify(opts: dict) -> dict:
    """事实层自洽 +（可选）与旧库逐值对拍。"""
    checks: list[dict] = []

    def add(cid: str, name: str, status: str, detail: str = "") -> None:
        checks.append({"id": cid, "name": name, "status": status, "detail": detail})
        mark = {"PASS": "✓", "WARN": "⚠", "FAIL": "✗", "SKIP": "·"}.get(status, "?")
        log(f"  {mark} {cid} {name}" + (f" —— {detail}" if detail else ""))

    units = _iter_units()
    if opts.get("days"):
        # `--date/--start/--end` 也可用来**只验那几天**（事故复现、单日复核都靠它；
        # 否则 15k 单元里抽样根本抽不到你刚改坏的那一份）
        _d = set(opts["days"])
        units = [u for u in units if u[2] in _d]
        log(f"  （按日期过滤：只验 {sorted(_d)}，命中 {len(units)} 个单元）")
    bad_month = [u for u in units if u[2].startswith("__坏月目录__")]
    units = [u for u in units if not u[2].startswith("__坏月目录__")]
    if bad_month:
        add("V1", "目录契约", "FAIL",
            f"非法月份目录 {len(bad_month)} 个：{[u[2] for u in bad_month][:5]}")
    else:
        add("V1", "目录契约", "PASS", f"{len(units)} 个单元，路径形态全部合法")
    if not units:
        add("V2", "单元存在", "FAIL", "事实层一个 parquet 都没有")
        return {"checks": checks, "failed": 1, "warned": 0, "verdict": "FAIL"}

    miss_meta, bad_meta, bad_reb = [], [], []
    for ds, fq, day in units:
        doc = _meta_doc(ds, fq, day)
        if doc is None:
            miss_meta.append(f"{ds}/{fq or '-'}/{day}")
            continue
        lack = [k for k in META_KEYS if k not in doc]
        if lack:
            bad_meta.append(f"{ds}/{fq or '-'}/{day}: 缺键 {lack}")
            continue
        if doc.get("source_kind") not in SOURCE_KINDS:
            bad_meta.append(f"{ds}/{fq or '-'}/{day}: source_kind 非法 {doc.get('source_kind')!r}")
        if not isinstance(doc.get("rows"), int):
            bad_meta.append(f"{ds}/{fq or '-'}/{day}: rows 非整数")
        if not isinstance(doc.get("rebuildable"), bool):
            bad_meta.append(f"{ds}/{fq or '-'}/{day}: rebuildable 非布尔")
        elif doc["rebuildable"] != (doc.get("source_kind") == "raw"):
            bad_reb.append(f"{ds}/{fq or '-'}/{day}: source_kind={doc.get('source_kind')} 但 "
                           f"rebuildable={doc['rebuildable']}（**把基线说成可重建**）")
        cov = doc.get("cover")
        if not (isinstance(cov, dict) and cov.get("start") and cov.get("end")):
            bad_meta.append(f"{ds}/{fq or '-'}/{day}: cover 形态非法 {cov!r}")
    if miss_meta:
        add("V2", "元数据齐备", "FAIL", f"缺 _meta.json {len(miss_meta)} 个：{miss_meta[:5]}")
    elif bad_meta or bad_reb:
        add("V2", "元数据齐备", "FAIL",
            f"非法 {len(bad_meta) + len(bad_reb)} 个：{(bad_meta + bad_reb)[:5]}")
    else:
        add("V2", "元数据齐备", "PASS", f"{len(units)} 个 _meta 键齐、rebuildable 与来源一致")

    n_rows = len(units) if opts.get("full") else min(len(units), int(opts.get("sample") or 200))
    step = max(1, len(units) // max(1, n_rows))
    picked = units[::step][:n_rows]
    bad = []
    for ds, fq, day in picked:
        try:
            n, _lo, _hi = parquet_facts(fact_path(ds, fq, day), DATASETS[ds]["day_col"])
            want = _read_meta_rows(ds, fq, day)
            if want is None or want != n:
                bad.append(f"{ds}/{fq or '-'}/{day}: 文件 {n} 行 ≠ meta {want}")
        except Exception as e:                                   # noqa: BLE001
            bad.append(f"{ds}/{fq or '-'}/{day}: 读 footer 失败 {type(e).__name__}: {e}")
    add("V3", "_meta 行数 == 文件行数", "FAIL" if bad else "PASS",
        f"{len(bad)}/{len(picked)} 不符：{bad[:5]}" if bad
        else f"抽验 {len(picked)}/{len(units)} 全部一致")

    n_sha = len(units) if opts.get("full") else min(len(units), int(opts.get("sample") or 20))
    step = max(1, len(units) // max(1, n_sha))
    bad = []
    for ds, fq, day in units[::step][:n_sha]:
        want, got = _read_meta_sha(ds, fq, day), file_sha256(fact_path(ds, fq, day))
        if not want or want != got:
            bad.append(f"{ds}/{fq or '-'}/{day}: meta {want[:12]}… ≠ 实算 {got[:12]}…")
    add("V4", "指纹可复算", "FAIL" if bad else "PASS",
        f"{len(bad)} 不符：{bad[:5]}" if bad
        else f"抽验 {min(len(units), n_sha)}/{len(units)} sha256 与元数据一致")

    # V5 期望集合（与 QC F2 同源）
    try:
        doc = json.loads(INVENTORY_PATH.read_text(encoding="utf-8"))
    except Exception:                                            # noqa: BLE001
        doc = None
    if not doc:
        add("V5", "期望集合完整", "SKIP", f"没有 {INVENTORY_PATH.name}（先跑 `--plan` 定版）")
    else:
        have: dict[tuple[str, str], set] = {}
        for ds, fq, day in units:
            have.setdefault((ds, fq), set()).add(day)
        missing = []
        _days = set(opts.get("days") or [])
        for g in doc.get("groups", []):
            key = (g["dataset"], g["freq"])
            exp = set(g.get("expected_days") or [])
            if _days:                       # 按日期过滤时，期望集合同步收窄（否则会假红一片）
                exp &= _days
            if not exp:
                continue
            miss = exp - have.get(key, set())
            if miss:
                missing.append((key, sorted(miss)))
        if missing:
            tot = sum(len(m) for _k, m in missing)
            add("V5", "期望集合完整", "FAIL",
                f"缺 {tot} 个单元：" + "；".join(
                    f"{k[0]}/{k[1] or '-'} 缺 {len(m)} 天(如 {m[0]})" for k, m in missing[:4]))
        else:
            add("V5", "期望集合完整", "PASS", f"{len(have)} 组、{len(units)} 单元与期望集合一致")

    if opts.get("against_lake"):
        con = connect_lake()
        inv_l = lake_inventory(con)
        # 已点名的差异（raw_fuller / raw_only）**不算不等** —— 否则"按口径该多的那几天"
        # 会被 V6 判成失败，逼着人去放宽判据。判法：账本里有点名 **且** 事实层行数 ==
        # 账本记录的 raw_rows ⇒ 记"已点名差异"，只有**没被点名的差异**才判红。
        try:
            _cl = {((it.get("dataset"), it.get("freq") or "", it.get("day")), it.get("kind"),
                    int(it.get("raw_rows") or 0))
                   for it in (json.loads(CONFLICT_PATH.read_text(encoding="utf-8"))
                              .get("items") or [])
                   if it.get("kind") in ("raw_fuller", "raw_only")}
        except Exception:                                        # noqa: BLE001
            _cl = set()
        _acc = {}
        for (k, kind, rr) in _cl:
            _acc.setdefault(k, []).append((kind, rr))
        diffs, n_eq, n_acc = [], 0, 0
        for (ds, fq, day), want in sorted(inv_l.items()):
            if not fact_path(ds, fq, day).exists():
                diffs.append(f"{ds}/{fq or '-'}/{day}: 旧库 {want} 行，事实层无文件")
                continue
            got = _read_meta_rows(ds, fq, day)
            if got == want:
                n_eq += 1
                continue
            keys = _acc.get((ds, fq, day)) or []
            if any(rr == got for _k, rr in keys):
                n_acc += 1                     # 差异已在 source_conflicts.json 里逐条点名
                continue
            diffs.append(f"{ds}/{fq or '-'}/{day}: 旧库 {want} 行 vs 事实层 {got} 行"
                         f"（{_meta_doc(ds, fq, day).get('source_kind')}）")
        add("V6", "与旧库逐值对拍", "FAIL" if diffs else "PASS",
            f"{len(diffs)} 处**未点名**的不等：{diffs[:5]}" if diffs
            else f"{len(inv_l)} 个旧库单元（**全量**，非抽样）：逐值相等 {n_eq} 个 + "
                 f"已点名差异 {n_acc} 个（raw_fuller/raw_only，账本对得上）")

        # ── V7：「raw 与库不一致」的每一条都必须**复现点名**（Lead 2026-10-28 批）──────
        # 只靠记账不算判据：V7 把 `source_conflicts.json` 的每条**再核一遍**——
        #   · raw_short  ⇒ 事实层必须是基线、行数必须 == 旧库当前实测行数（差额可复算）；
        #   · raw_fuller ⇒ 事实层必须来自 raw、行数 == 账本里的 raw_rows，且旧库实测 == lake_rows；
        #   · raw_only   ⇒ 事实层必须来自 raw，且旧库实测确实没有这一单元（0/缺）；
        #   · 任何一条对不上 ⇒ FAIL（账本与事实层打架，必有一边错）。
        try:
            cdoc = json.loads(CONFLICT_PATH.read_text(encoding="utf-8"))
            items = cdoc.get("items") or []
        except Exception:                                        # noqa: BLE001
            items = []
        if not items:
            add("V7", "raw↔库差异可复现点名", "SKIP",
                f"没有差异账本（{CONFLICT_PATH.name} 缺失或空）—— 本次无可核")
        else:
            bad7, n7 = [], 0
            for it in items:
                ds, fq, day = it.get("dataset"), it.get("freq") or "", it.get("day")
                kind = it.get("kind")
                n7 += 1
                doc = _meta_doc(ds, fq, day)
                live = int(inv_l.get((ds, fq, day)) or 0)
                if doc is None:
                    bad7.append(f"{ds}/{fq}/{day}: 账本有、事实层无 _meta")
                    continue
                sk = doc.get("source_kind")
                if kind == "raw_short":
                    if sk != "lake_baseline":
                        bad7.append(f"{ds}/{fq}/{day}: raw_short 但 source_kind={sk}"
                                    f"（应保留基线）")
                    elif live != int(it.get("lake_rows") or 0):
                        bad7.append(f"{ds}/{fq}/{day}: 账本 lake_rows={it.get('lake_rows')} "
                                    f"≠ 旧库实测 {live}")
                    elif int(doc.get("rows") or -1) != live:
                        bad7.append(f"{ds}/{fq}/{day}: 事实层 {doc.get('rows')} 行 ≠ 旧库 {live} 行")
                elif kind in ("raw_fuller", "raw_only"):
                    if sk != "raw":
                        bad7.append(f"{ds}/{fq}/{day}: {kind} 但 source_kind={sk}（应写 raw）")
                    elif int(doc.get("rows") or -1) != int(it.get("raw_rows") or 0):
                        bad7.append(f"{ds}/{fq}/{day}: 事实层 {doc.get('rows')} 行 ≠ 账本 "
                                    f"raw_rows={it.get('raw_rows')}")
                    elif live != int(it.get("lake_rows") or 0):
                        bad7.append(f"{ds}/{fq}/{day}: 账本 lake_rows={it.get('lake_rows')} "
                                    f"≠ 旧库实测 {live}")
                elif kind == "raw_half_shard":
                    # 🔴 2026-10-30（Lead 抓到）：V7 的白名单没跟上**新增 kind** ——
                    #    `raw_half_shard`（半截分片 ⇒ 保留基线）是当晚新加的，12 条全部被报成
                    #    「未知 kind」。判据白名单与 kind 的枚举**必须同源**，否则每加一个 kind
                    #    就要手工追一次（迟早再漏）。
                    #    语义：保留基线 ⇒ 事实层应是 `lake_baseline` 且行数 == 旧库该日行数。
                    if sk != "lake_baseline":
                        bad7.append(f"{ds}/{fq}/{day}: raw_half_shard 但 source_kind={sk}"
                                    f"（应保留基线）")
                    elif int(doc.get("rows") or -1) != live:
                        bad7.append(f"{ds}/{fq}/{day}: 事实层 {doc.get('rows')} 行 ≠ 旧库 {live} 行")
                else:
                    bad7.append(f"{ds}/{fq}/{day}: 未知 kind {kind!r}")
            add("V7", "raw↔库差异可复现点名", "FAIL" if bad7 else "PASS",
                f"{len(bad7)}/{n7} 条对不上：{bad7[:4]}" if bad7
                else f"{n7} 条差异逐条复现：raw_short 均保留基线且行数 == 旧库实测；"
                     f"raw_fuller/raw_only 均为 raw 版且行数 == 账本。"
                     f"口径 = {cdoc.get('policy', '')[:60]}…")
    else:
        add("V6", "与旧库逐值对拍", "SKIP", "本次未传 --against-lake")
        add("V7", "raw↔库差异可复现点名", "SKIP", "本次未传 --against-lake")

    # ── V8：**A1 全表口径**（Lead 2026-10-30 批准；形态 ⑰「两把尺子」+ ⑱「账本当全集」的落点）──
    #    A1 的定义**只能用全表**：
    #        A1 := Σ_表 (count(v2) − count(冻结基线))
    #    绝对**禁止**用账本 `Σdelta` 代替它 —— 账本只记"有差异"的单元、且重跑会改写，
    #    两把尺子只在前者碰巧对齐时相等（2026-10-30 实测：账本 1,976,656 vs A1 607,721）。
    #    v2 还没重做完时本条会 FAIL，报出「还差多少行」—— 那正是 cutover 的重做面。
    try:
        _bl = resolve_baseline_lake()
        if _bl is None:
            add("V8", "A1（全表：v2 − 冻结基线）", "SKIP", "没有冻结基线可对（未切库形态）")
        else:
            import duckdb as _dd
            _v2 = _dd.connect()
            _v2.execute("SET threads=4")
            _os_env = os.environ.pop("ADATA_LAKE_OVERRIDE_DATA_PATH", None)
            try:
                lake_attach(_v2, "crypto", ro=True, use=False)          # v2（在役库，默认路径）
            finally:
                if _os_env is not None:
                    os.environ["ADATA_LAKE_OVERRIDE_DATA_PATH"] = _os_env
            import duckdb as _dd2
            _old = _dd2.connect()
            _old.execute("SET threads=4")
            os.environ["ADATA_LAKE_OVERRIDE_DATA_PATH"] = "1"
            lake_attach(_old, "crypto", ro=True, use=False,
                        catalog_override=_bl / "catalog.db", data_override=_bl / "data")
            _a1 = 0
            _per = {}
            for _t in ("kline", "funding", "open_interest", "long_short", "taker_ratio", "metrics_5m"):
                _a = _v2.execute(f"SELECT count(*) FROM crypto.{_t}").fetchone()[0]
                _b = _old.execute(f"SELECT count(*) FROM crypto.{_t}").fetchone()[0]
                _a1 += int(_a) - int(_b)
                _per[_t] = int(_a) - int(_b)
            _v2.close()
            _old.close()
            # 事实层总行数（全库扫：读每个单元的 `_meta.rows`，**不从账本取集合**）
            # 事实层总行数：从每个单元的 _meta.rows 累加（全库扫，不从账本取集合）
            _fact_rows = 0
            for _u in units:
                _doc = _meta_doc(_u[0], _u[1] or "", _u[2])
                if _doc:
                    _fact_rows += int(_doc.get("rows") or 0)
            _base_rows = 941282237        # 冻结基线总行数（P4.2 定版，见 进展_20261028.md §7.3）
            # 🔴 2026-10-30：`metrics_5m` 在 A1 **两边都扣掉** —— 它不是"重做面"，是**已知边界**。
            #    AGENTS「已知边界 1」：归档源（n2）**必须**直写业务层才能打穿 30 天墙，
            #    而 2026-11-04 起它的**原始层也能物化进事实层**（`ARCHIVE_DATASETS`，
            #    DEF-20261102-09）⇒ 事实层的 metrics 行数已不再"恒等于基线"，但**仍不等于业务层**
            #    （业务层还有基线没有的日子/标的）⇒ 这一项照旧两边扣除、不参与 A1 判定。
            #    ⚠️ 不是放宽：**其余 5 张表照旧严格判**；metrics 的偏差仍**报出来**，
            #       它的正确性由 C15（逐单元 count）/ C15b（内容摘要）/ C14（账本对账）管，
            #       「可重建」则由 `_meta.rebuildable`（raw 物化的日=true）+ 对拍域的事实层背书管。
            _M5_BASE = 1463188        # `metrics_5m` 的冻结基线行数（13 天，2026-10-12~10-25）
            _m5_fact = 0
            for _u in units:
                if _u[0] == "metrics_5m":
                    _doc2 = _meta_doc(_u[0], _u[1] or "", _u[2])
                    if _doc2:
                        _m5_fact += int(_doc2.get("rows") or 0)
            _a1_eff = _a1 - int(_per.get("metrics_5m", 0) or 0)
            _want_eff = (_fact_rows - _m5_fact) - (_base_rows - _M5_BASE)
            _gap = _want_eff - _a1_eff
            _m5_note = (f"；**metrics_5m 差 {int(_per.get('metrics_5m', 0)):+,} 行 = n2 归档源"
                        f"直写业务层**（已知边界 1）⇒ 两边已扣除，不参与判定"
                        f"（其正确性由 C15/C15b/C14 管）"
                        if int(_per.get("metrics_5m", 0) or 0) else "")
            if abs(_gap) <= 1000:
                add("V8", "A1（全表：v2 − 冻结基线）", "PASS",
                    f"A1 = {_a1:+,}（含 metrics_5m {int(_per.get('metrics_5m', 0)):+,}）"
                    f"｜**A1_eff（扣除 metrics_5m）= {_a1_eff:+,}**"
                    f"｜事实层 − 基线 = {_want_eff:+,}（差 {_gap:+,}）｜逐表 {_per}"
                    + _m5_note)
            else:
                add("V8", "A1（全表：v2 − 冻结基线）", "FAIL",
                    f"A1_eff = {_a1_eff:+,} 但事实层 − 基线 = {_want_eff:+,} ⇒ "
                    f"**v2 落后 {_gap:,} 行**（= cutover 的重做面）｜逐表 {_per}" + _m5_note)
    except Exception as _ex:                                     # noqa: BLE001
        add("V8", "A1（全表：v2 − 冻结基线）", "WARN", f"算不出来：{type(_ex).__name__}: {str(_ex)[:140]}")

    failed = sum(1 for c in checks if c["status"] == "FAIL")
    warned = sum(1 for c in checks if c["status"] == "WARN")
    return {"checks": checks, "failed": failed, "warned": warned,
            "verdict": "FAIL" if failed else ("WARN" if warned else "PASS")}


# ---------------------------------------------------------------- 参数 / 自检 / main

def _bad_args(msg: str) -> None:
    """用法错误统一出口：**rc=2**（CLI 接口规范：bad_args→2，数据/自洽失败→1）。"""
    print(f"bad_args: {msg}（--help 看用法）", file=sys.stderr, flush=True)
    raise SystemExit(2)


def parse_args(argv: list) -> dict:
    p = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    for flag in ("--plan", "--from-lake", "--from-raw", "--verify", "--self-test",
                 "--dry-run", "--resume", "--json", "--full", "--against-lake",
                 "--raw-wins-always", "--skip-mem-guard", "--keep-stage",
                 "--refresh-inventory", "--rebuild-progress", "--emit-day-source",
                 "--emit-raw-fuller", "--quiet", "--merge-vision", "--check-daysource"):
        p.add_argument(flag, action="store_true",
                       dest=flag.lstrip("-").replace("-", "_"))
    p.add_argument("--date", action="append", default=[])
    p.add_argument("--start")
    p.add_argument("--end")
    p.add_argument("--datasets")
    p.add_argument("--freqs")
    # 🔴 2026-10-29（生产就绪轮）：**按标的切片**。1m 档单天 527 只 × 1440 根 = 76 万行，
    #    整批回放实测 WS 19.4 GB（内存红线 85% 被打爆两次）⇒ 必须能分批。
    #    `--symbols A,B,C` / `--symbols @file`（每行一个）/ 省略 = 全部（行为不变）。
    p.add_argument("--symbols", dest="symbols")
    p.add_argument("--limit", type=int)
    p.add_argument("--sample", type=int)
    p.add_argument("--baseline-lake", dest="baseline_lake")
    a = vars(p.parse_args(argv))
    global BASELINE_LAKE
    if a.get("baseline_lake"):
        BASELINE_LAKE = Path(a["baseline_lake"])

    days: set[str] | None = None
    if a.get("date"):
        for d in a["date"]:
            date.fromisoformat(d)
        days = set(a["date"])
    if a.get("start") or a.get("end"):
        lo = a.get("start") or (min(days) if days else None)
        hi = a.get("end") or (max(days) if days else None)
        if not lo or not hi:
            _bad_args("--start/--end 需要成对给（或与 --date 合用）")
        rng = set(day_list(lo, hi))
        days = rng if days is None else (days & rng)
    a["days"] = days
    # `--symbols`：按标的切片（大档位分批用；省略 = 全部，行为不变）
    _syms = (a.get("symbols") or "").strip()
    if _syms:
        if _syms.startswith("@"):
            _p = Path(_syms[1:])
            if not _p.is_file():
                _bad_args(f"--symbols @file 不存在：{_p}")
            a["symbol_filter"] = {x.strip().upper() for x in
                                  _p.read_text(encoding="utf-8").splitlines() if x.strip()}
        else:
            a["symbol_filter"] = {x.strip().upper() for x in _syms.split(",") if x.strip()}
        # 🔴🔴 2026-10-29（**实测事故 → 已修**）：切片落盘**必须合并写**，否则整天文件被替换。
        #   现场：`--symbols BTCUSDT,ETHUSDT` 落盘后，那天 1m 的事实层从 **527 只 变成 2 只**。
        #   修法见下面落盘处的 `UNION ALL BY NAME`（已有文件里"本批之外"的标的先保留，
        #   `read_parquet` 流式扫描 ⇒ 不会因此爆内存）。
        #   ⇒ 现在切片可以正常分批用（1m 这种大档位必须分批，见 `_raw_group` 的内存注释）。
        log(f"--symbols ⇒ 只处理 {len(a['symbol_filter'])} 个标的"
            f"（落盘**合并**：已有文件里其余标的保留）")
        # 🔴 2026-10-29（分批实测，第 2 个坑）：切片模式下**自动按 raw 为准**（= `--raw-wins-always`）。
        #    为什么必须：`raw_short` 的判据是"raw 行数 < 基线行数"。切片时哪怕基线也按切片算，
        #    raw 仍会**略少** —— 因为原始层里有"全零量标的"（`zero_volume_served`：
        #    取回 1440 根但 volume 全 0，被 `trim_trailing_zero_bars` 正确裁光），
        #    而旧库基线里那些是**假 bar**。实测：60 只切片 ⇒ 解析 84,960 行 < 基线 86,400 行
        #    ⇒ 判 `raw_short` ⇒ **整批一行不落盘**（302 秒白跑）。
        #    ⇒ 切片语义本来就该是"我用 raw 重建这部分"，不是"比谁行多"。
        #    ⚠️ **留痕不省**：`raw_short` 的差异照旧进差异账本（`_add_conf`），只是不再阻止落盘。
        if not a.get("raw_wins_always"):
            a["raw_wins_always"] = True
            log("    切片模式 ⇒ 自动按 raw 为准（`--raw-wins-always`；差异**照旧记账本**，不静默）")
    else:
        a["symbol_filter"] = None
    # `--date D` 的语义 = **单日重做**（方案 §5 P2.D）⇒ 显式点名即强制重写；
    # `--start/--end` 只是**筛选**（不强制），免得"缩范围看一眼"变成大批重跑。
    a["force"] = bool(a.get("date"))
    if a.get("datasets"):
        ds = [s.strip() for s in str(a["datasets"]).split(",") if s.strip()]
        unknown = [s for s in ds if s not in DATASETS]
        if unknown:
            raise SystemExit(f"--datasets 有未知数据集 {unknown}（可用：{list(DATASET_ORDER)}）")
        a["datasets"] = ds
    if a.get("freqs"):
        fq = [s.strip() for s in str(a["freqs"]).split(",") if s.strip()]
        unknown = [s for s in fq if s not in FREQS]
        if unknown:
            raise SystemExit(f"--freqs 有未知周期 {unknown}（可用：{list(FREQS)}）")
        a["freqs"] = fq
    # `merge_vision` 列进"动作"只为让它走到 main 的**显式 not-implemented**
    # （DEF-20261111-17）；不给它实现、也不让它落进下面的泛化"未知动作"分支。
    acts = [k for k in ("plan", "from_lake", "from_raw", "merge_vision", "verify", "self_test",
                        "rebuild_progress", "emit_day_source", "emit_raw_fuller",
                        "check_daysource")
            if a.get(k)]
    if len(acts) != 1:
        _bad_args("必须且只能给一个动作：--plan / --from-lake / --from-raw / "
                  "--verify / --self-test / --rebuild-progress / "
                  "--emit-day-source / --emit-raw-fuller / --check-daysource")
    return a


def mem_guard(opts: dict) -> None:
    """跑重活前自检内存红线（AGENTS 硬约束 8：超过 85% 就别开重活）。"""
    if opts.get("skip_mem_guard"):
        return
    try:
        from 内存守卫 import check_or_die
        ok, why = check_or_die(quiet=True)
        if not ok:
            raise SystemExit(f"内存红线：{why}（--skip-mem-guard 可跳过，但不建议）")
    except SystemExit:
        raise
    except Exception as e:                                       # noqa: BLE001
        log(f"  ⚠️ 内存守卫不可用（继续）：{type(e).__name__}: {e}")


def self_test() -> int:
    """自检：把**契约里最容易写错的三条**做成可红断言（`--self-test`）。"""
    ok = fail = 0
    tmp_root = ROOT / "_tmp" / f"fact_selftest_{os.getpid()}"

    def chk(name: str, cond: bool, detail: str = "") -> None:
        nonlocal ok, fail
        if cond:
            ok += 1
            print(f"  ✓ {name}")
        else:
            fail += 1
            print(f"  ✗ {name} {detail}")

    chk("kline 带 freq 层", fact_path("kline", "5m", "2026-10-23").as_posix().endswith(
        "crypto/kline/5m/2026-10/2026-10-23.parquet"),
        fact_path("kline", "5m", "2026-10-23"))
    chk("funding 不带 freq 层", fact_path("funding", "", "2026-10-23").as_posix().endswith(
        "crypto/funding/2026-10/2026-10-23.parquet"), fact_path("funding", "", "2026-10-23"))
    chk("_meta 与日文件同目录且不同名",
        meta_path("kline", "1m", "2026-10-23").parent == fact_path("kline", "1m", "2026-10-23").parent
        and meta_path("kline", "1m", "2026-10-23").name == "2026-10-23_meta.json")

    cases = {
        "BTCUSDT.klines.1m": ("kline", "1m"),
        "BTCUSDT.klines.5m": ("kline", "5m"),
        "BTCUSDT.klines.5m_A": None,          # 事故遗留坏 ident
        "BTCUSDT.klines": None,               # E-04：不带周期的旧形态
        # 🔴 2026-10-29（生产就绪轮，B 方案）**改了口径**：vision 静态站的 kline CSV 现在**算数**
        #    —— 原口径把它们一律当"另一条清洗通道"忽略，后果是"只有静态站才有的标的"
        #    （退市 / API 取不到的那批，实测 10-23 有 6 只）永远进不了事实层。
        #    归档文件的覆盖由 **zip 文件名**决定（月度=整月、日度=那一天），是权威的，
        #    不会犯「按请求参数夸大覆盖」那个错 —— 那个错才是不认 CSV 的初衷。
        "BTCUSDT.klines.1m.csv": ("kline", "1m"),        # 月度档
        "BTCUSDT.klines.15m.d.csv": ("kline", "15m"),    # 日度档（.d 避开与月度档同名）
        "BTCUSDT.klines.nope.csv": None,                 # 非法周期仍不认
        "BTCUSDT.fundingRate.csv": None,                 # 非 kline 的 CSV 归档仍不认
        "BTCUSDT.metrics.csv": None,
        "BTCUSDT.funding": ("funding", ""),
        "BTCUSDT.fundingRate": None,          # 归档通道
        "BTCUSDT.open_interest": ("open_interest", ""),
        "BTCUSDT.taker_ratio": ("taker_ratio", ""),
        "BTCUSDT.long_short.global_account": ("long_short", ""),
        "BTCUSDT.long_short.nope": None,
        "exchange_info": None,
        "BTCUSDT.markPriceKlines": None,
        "BTCUSDT.metrics": None,
    }
    for ident, want in cases.items():
        got = classify_ident(ident)
        g = (got[0], got[1]) if got else None
        chk(f"ident {ident}", g == want, f"got={g} want={want}")

    def _meta_bad(doc: dict) -> list[str]:
        bad = []
        if [k for k in META_KEYS if k not in doc]:
            bad.append("缺键")
        if doc.get("rebuildable") != (doc.get("source_kind") == "raw"):
            bad.append("rebuildable 与 source_kind 不一致")
        return bad

    good = {"source_kind": "raw", "rebuildable": True, "source_detail": "",
            "cover": {"start": "x", "end": "y"}, "rows": 1, "sha256": "x",
            "generated_at": "", "tool_version": "v"}
    chk("基线标 rebuildable=true ⇒ 判出", _meta_bad({**good, "source_kind": "lake_baseline"}) != [])
    chk("raw 标 rebuildable=false ⇒ 判出", _meta_bad({**good, "rebuildable": False}) != [])
    chk("合规 meta ⇒ 零问题", _meta_bad(good) == [])
    chk("缺键 ⇒ 判出", _meta_bad({k: v for k, v in good.items() if k != "sha256"}) != [])

    # ⑤b `decide_kind`：**半截分片必须压过"行数比较"**（2026-10-29 事故级防线）
    _k = decide_kind(planned=528, served=198, rows=19008, lake_rows=9266,
                     raw_wins_always=False)
    chk("半截分片 + 行数更多 ⇒ 仍判 raw_half_shard（不是 raw_fuller）",
        _k[0] == "raw_half_shard", f"得到 {_k[0]}")
    chk("半截分片 + 有基线 ⇒ 不写盘（保留基线，防 A1b 那 69,387 行被吃掉）",
        _k[1] is False, f"{_k[1]}")
    _k2 = decide_kind(planned=528, served=198, rows=19008, lake_rows=None,
                      raw_wins_always=True)
    chk("半截分片 + 无基线 + --raw-wins-always ⇒ 写但仍标半截",
        _k2[0] == "raw_half_shard" and _k2[1] is True, f"{_k2[0]}/{_k2[1]}")
    _k3 = decide_kind(planned=528, served=528, rows=19008, lake_rows=9266,
                      raw_wins_always=False)
    chk("完整回放 + 行数更多 ⇒ raw_fuller（旧口径不受影响）",
        _k3[0] == "raw_fuller" and _k3[1] is True, f"{_k3[0]}")
    _k4 = decide_kind(planned=528, served=528, rows=9000, lake_rows=9266,
                      raw_wins_always=False)
    chk("完整回放 + 行数更少 ⇒ raw_short 且保留基线",
        _k4[0] == "raw_short" and _k4[1] is False, f"{_k4[0]}/{_k4[1]}")

    # ⑭ C3 分母语义（2026-11-10 Lead 批）：两条负例必须能变红。
    chk("⑭a 负例B：分片对这天**一行都没有**（pre_n=0）⇒ 记 served、**不判缺**"
        "（否则 1,493 天被误判 raw_half_shard、回填一行没落）",
        _served_empty(0) is True, f"_served_empty(0)={_served_empty(0)}")
    chk("⑭b 取数**没报**原始行数（pre_n=-1）⇒ **不算 served**（fail-closed：未知≠没有）",
        _served_empty(-1) is False, f"_served_empty(-1)={_served_empty(-1)}")
    chk("⑭c 负例A：`_consume` 抛错 ⇒ 该 ident 不进 served ⇒ planned>served **仍判 raw_half_shard**"
        "（分母修正不许把真半截变成静默通过）",
        decide_kind(planned=528, served=500, rows=19008, lake_rows=9266,
                    raw_wins_always=True)[0] == "raw_half_shard",
        f"{decide_kind(planned=528, served=500, rows=19008, lake_rows=9266, raw_wins_always=True)[0]}")

    # ⑮ 负例C（2026-11-10）：**逐日窄取抛错 ⇒ 该 (ident,日) 必须进 `raw_unservable`**
    #    语义 = "这一天这个 ident 答不了" ⇒ 从 `planned` 分母扣掉，不是"缺数据"。
    #    这条能变红：把 `_unservable_on_error` 改成 pass 即红。
    _r15: dict = {}
    _unservable_on_error("kline", "1d", "2024-09-01", "AERGOUSDT.klines.1d.csv", _r15)
    _uns15 = {i for (d2, f2, dd, i) in (_r15.get("raw_unservable_idents") or set())
              if d2 == "kline" and f2 == "1d" and dd == "2024-09-01"}
    chk("⑮a 负例C：逐日窄取**抛错** ⇒ 记入 `raw_unservable`（键 + ident 集合两处都要有）",
        _r15.get("raw_unservable", {}).get(unit_key(("kline", "1d", "2024-09-01")))
        == "AERGOUSDT.klines.1d.csv" and _uns15 == {"AERGOUSDT.klines.1d.csv"},
        f"raw_unservable={_r15.get('raw_unservable')} idents={_uns15}")
    chk("⑮b 负例C：抛错的 ident 必须**从 planned 分母扣掉**（扣完 planned 应为 0，不判缺）",
        len({"AERGOUSDT.klines.1d.csv"} - _uns15) == 0,
        f"扣后 planned={len({'AERGOUSDT.klines.1d.csv'} - _uns15)}")

    # ⑯ `day_source` 陈旧判据（Lead 2026-11-10 批 B）—— 三条都要能变红。
    #    起因：day_source 写于 17:29、source_conflicts 21:17 才更新 ⇒ 27 个单元停在
    #    默认归类 source_never_had（19 个其实是 raw_half_shard），而"陈旧得看不出来"。
    chk("⑯a 冲突账本比 day_source **新** ⇒ 必须判红（这就是本次事故的形态）",
        _daysource_stale_problem("2026-11-10 17:29:47", "2026-11-10 21:17:01") is not None,
        str(_daysource_stale_problem("2026-11-10 17:29:47", "2026-11-10 21:17:01"))[:80])
    chk("⑯b day_source **不早于**冲突账本 ⇒ 必须绿（正常态，不许误报）",
        _daysource_stale_problem("2026-11-10 21:27:58", "2026-11-10 21:17:01") is None
        and _daysource_stale_problem("2026-11-10 21:17:01", "2026-11-10 21:17:01") is None,
        "equal/newer 均应为 None")
    chk("⑯c 缺 `emitted_at`（老文件）或读不到冲突时间 ⇒ **一律判红**（fail-closed，"
        "不许把'无法证明不陈旧'当通过）",
        _daysource_stale_problem(None, "2026-11-10 21:17:01") is not None
        and _daysource_stale_problem("2026-11-10 21:27:58", None) is not None,
        "缺值两条都应判红")

    # ⑰ 零量裁剪的**作用域**（Lead 批 C）：`allow_trim` 两态必须分开，且默认保持旧行为。
    #    夹具坑：`is_zero_vol_bar` 判的是**下标 5 与 6**（volume **且** quote_volume），
    #    行数还要 ≥ `bars_per_day(freq)`（1d ⇒ 1 根）才会触发裁剪。
    _E17 = _raw_engine()
    _zrow = (0, 1.0, 1.0, 1.0, 1.0, 0.0, 0.0, 0, 0.0, 0.0)
    _zrows = [_zrow] * 3
    _t17 = _E17.trim_trailing_zero_bars(_zrows, "1d")
    _f17 = _E17.trim_trailing_zero_bars(_zrows, "1d", allow_trim=False)
    chk("⑰a 退市标的（allow_trim=True）⇒ 零量尾**被裁**（旧行为不变，purge 成果不倒退）",
        len(_t17[0]) == 0 and _t17[1] == 3, f"保留 {len(_t17[0])} 根 / 裁 {_t17[1]} 根")
    chk("⑰b 未退市（allow_trim=False）⇒ 零量尾**一根不裁**"
        "（AERGOUSDT 2025-03-28~04-15 那 19 天存续期零成交）",
        len(_f17[0]) == 3 and _f17[1] == 0, f"保留 {len(_f17[0])} 根 / 裁 {_f17[1]} 根")
    # ⑱ 层次一收窄**不许把 `raw_half_shard` 的输入搞没**（Lead 2026-11-11 ③，是 ② 的必要配对）。
    _plan18 = {"groups": {"kline|1d": {"dataset": "kline", "freq": "1d", "idents": {
        "X.klines.1d.csv": [{"dir": "2026-10-06", "s": "2026-10-06", "e": "2026-10-31",
                             "partial": True, "src": "caller"}]}}}}
    _pd18 = plan_days(_plan18)[("kline", "1d")]
    chk("⑱a 覆盖不全（`partial=True`）的分片必须进 `partial` 桶、**不进** `raw` 桶"
        "（收窄不许把『覆盖不全』洗成『可重建』）",
        "2026-10-06" in _pd18["partial"] and "2026-10-06" not in _pd18["raw"],
        f"raw={len(_pd18['raw'])} partial={len(_pd18['partial'])}")
    _k18 = decide_kind(planned=100, served=80, rows=5000, lake_rows=9000,
                       raw_wins_always=False)
    chk("⑱b 该日仍会被判 `raw_half_shard`（`served < planned` 的判据输入没被收窄搞没）",
        _k18[0] == "raw_half_shard" and _k18[1] is False, f"{_k18[0]}/{_k18[1]}")

    chk("⑰c 默认（不传 allow_trim）必须等价于 True —— **不动任何现有调用方**",
        _t17 == _E17.trim_trailing_zero_bars(_zrows, "1d", allow_trim=True),
        f"默认裁 {_t17[1]} 根 vs 显式True裁 "
        f"{_E17.trim_trailing_zero_bars(_zrows, '1d', allow_trim=True)[1]} 根")

    # ⑥ `onboard` 时间格式坑（2026-10-28 崩过整轮）：`dt_to_ms` 只认空格格式，`isoformat` 带 T
    try:
        from datetime import datetime as _dt
        _t = _dt(2025, 9, 17, 15, 45, 0)
        _space_ok = CS.dt_to_ms(_t.strftime("%Y-%m-%d %H:%M:%S")) == CS.dt_to_ms(_t)
        _iso_bad = False
        try:
            CS.dt_to_ms(_t.isoformat())
        except Exception:                                        # noqa: BLE001
            _iso_bad = True
        chk("onboard 时间必须走空格格式（isoformat 会炸整轮）", _space_ok and _iso_bad,
            f"space_ok={_space_ok} iso_raises={_iso_bad}")
    except Exception as e:                                       # noqa: BLE001
        fail += 1
        print(f"  ✗ onboard 时间格式自检异常：{type(e).__name__}: {e}")

    try:
        import duckdb
        tmp_root.mkdir(parents=True, exist_ok=True)
        p = tmp_root / "x.parquet"
        con = duckdb.connect()
        con.execute("COPY (SELECT 'AAA' AS symbol, '5m' AS freq, "
                    "TIMESTAMP '2026-10-23 00:00:00' AS ts, 1.0 AS open, 2.0 AS high, "
                    "0.5 AS low, 1.5 AS close, 10.0 AS volume, 15.0 AS quote_volume, "
                    "3::BIGINT AS trades, 4.0 AS taker_buy_volume, "
                    "6.0 AS taker_buy_quote_volume, 'binance' AS source) "
                    f"TO '{_q(p)}' (FORMAT parquet)")
        n, lo, hi = parquet_facts(p, "ts")
        chk("footer 行数读回", n == 1, f"n={n}")
        chk("footer 时间范围可读", _iso(lo) == "2026-10-23 00:00:00", f"{_iso(lo)}~{_iso(hi)}")
        sh = file_sha256(p)
        chk("sha256 可复算", sh == file_sha256(p) and len(sh) == 64)
        with open(p, "ab") as f:
            f.write(b"\x00")
        chk("改一个字节 ⇒ sha 变", file_sha256(p) != sh)
        con.close()
    except Exception as e:                                       # noqa: BLE001
        fail += 1
        print(f"  ✗ parquet 落盘/读回自检异常：{type(e).__name__}: {e}")

    # ⑦ 归档源数据集物化（2026-11-04，DEF-20261102-09）：`archive_fact_upsert` 的三条硬性质
    #    —— 合并去重 / 缩水守卫 / meta 标 rebuildable=True。**用临时根，不碰真事实层**。
    #    负例化身：① 把合并那句改成 `SELECT … FROM _new`（丢掉旧文件）⇒ ⑦a 立刻红；
    #              ② 删掉 `if n_after < n_before` 守卫 ⇒ ⑦b 立刻红（文件被写小）。
    try:
        import datetime as _dtm
        _ar_root = tmp_root / "archive_fact"
        _d0 = _dtm.datetime(2026, 10, 25, 0, 0, 0)

        def _mrow(sym: str, minute: int) -> tuple:
            return (sym, "5m", _d0 + _dtm.timedelta(minutes=5 * minute),
                    1.0, 2.0, None, None, None, None, "binance_archive")

        _o1 = archive_fact_upsert("metrics_5m", "2026-10-25",
                                  [_mrow("AAAUSDT", 0), _mrow("AAAUSDT", 1)], root=_ar_root)
        chk("⑦a 首写：2 行进 parquet 且 meta.rebuildable=True",
            _o1["rows"] == 2
            and (_meta_doc := json.loads(meta_path("metrics_5m", "", "2026-10-25", _ar_root)
                                           .read_text(encoding="utf-8")))["rebuildable"] is True,
            f"rows={_o1.get('rows')} rebuildable={(json.loads(meta_path('metrics_5m', '', '2026-10-25', _ar_root).read_text(encoding='utf-8')).get('rebuildable'))}")
        _o2 = archive_fact_upsert("metrics_5m", "2026-10-25",
                                  [_mrow("AAAUSDT", 1), _mrow("BBBUSDT", 0)], root=_ar_root)
        chk("⑦a 增量**并入**（同键去重、新符号追加）⇒ 3 行（不是 2 行、也不是 4 行）",
            _o2["rows"] == 3, f"rows={_o2.get('rows')}（应 3）")
        _o3 = archive_fact_upsert("metrics_5m", "2026-10-25", [_mrow("AAAUSDT", 0)],
                                  replace=True, root=_ar_root)
        chk("⑦b 缩水守卫：整天重写成 1 行 ⇒ **拒绝**、文件仍是 3 行",
            _o3.get("shrunk") is True and _o3.get("rows") == 3,
            f"shrunk={_o3.get('shrunk')} rows={_o3.get('rows')}")
        _o4 = archive_fact_upsert("metrics_5m", "2026-10-25",
                                  [_mrow("AAAUSDT", 0), _mrow("AAAUSDT", 1),
                                   _mrow("BBBUSDT", 0), _mrow("CCCUSDT", 0)],
                                  replace=True, root=_ar_root)
        chk("⑦b 变多则放行（replace 4 行 > 3 行）⇒ 写成功",
            _o4.get("shrunk") is False and _o4.get("rows") == 4,
            f"shrunk={_o4.get('shrunk')} rows={_o4.get('rows')}")
        chk("⑦a 不留 `.parquet.tmp` 残骸（原子写）",
            not list(_ar_root.rglob("*.parquet.tmp")),
            f"{[str(x) for x in _ar_root.rglob('*.parquet.tmp')]}")
    except Exception as e:                                       # noqa: BLE001
        fail += 1
        print(f"  ✗ 归档源物化自检异常：{type(e).__name__}: {e}")

    finally:
        _wipe(tmp_root)

    print(f"自检：{ok} 通过 / {fail} 失败")
    return 0 if fail == 0 else 1


DAY_SOURCE_PATH: Path = FACT_CRYPTO / "_state" / "day_source.parquet"


def _daysource_stale_problem(ds_emitted_at, conflicts_generated_at) -> str | None:
    """`day_source` **陈旧判据**（Lead 2026-11-10 批 B）：返回问题描述，`None` = 绿。

    规则：**`day_source.emitted_at` 必须 ≥ `source_conflicts.generated_at`**。

    起因（实测，不是设想）：`day_source` 写于 **17:29:47**、`source_conflicts.json`
    **21:17:01** 才更新 ⇒ 27 个单元停在 `:3341` 的**默认值** `source_never_had`
    （其中 19 个其实是 `raw_half_shard`）—— 而**陈旧得看不出来**：它带着
    `source_kind`/`conflict_kind`，读的人（含 C3 之外的任何判据、以及接手的人）会当成事实判定。

    ⚠️ **缺值一律判红**（fail-closed）：读不到 `emitted_at`（老文件没这列）或读不到
       `source_conflicts.generated_at`，都等于"无法证明它不陈旧"，不许当通过。
    """
    if not ds_emitted_at:
        return ("`day_source` 缺 `emitted_at`（老文件无此列 ⇒ **无法证明不陈旧**）"
                " ⇒ 跑一次 `加密事实层 --emit-day-source` 重发")
    if not conflicts_generated_at:
        return ("读不到 `source_conflicts.generated_at` ⇒ **无法证明 day_source 不陈旧**"
                "（fail-closed；冲突账本坏了比账本旧更严重）")
    if str(ds_emitted_at) < str(conflicts_generated_at):
        return (f"`day_source` **陈旧**：emitted_at={ds_emitted_at} < "
                f"source_conflicts.generated_at={conflicts_generated_at}"
                f" ⇒ 跑一次 `加密事实层 --emit-day-source` 重发（这本账的归类是快照，"
                f"冲突变了它不会自动跟着变）")
    return None
#: 上界预筛的**取值快照**（供判据 F6 对拍：上界被调小即红，不许只写在注释里）
UPPER_BOUND_PATH: Path = FACT_CRYPTO / "_state" / "upper_bound.json"
#: 「raw 既多又少」的逐单元双向账（A1b 的正式交付物，2026-10-28 Lead 拍板）
RAW_FULLER_PATH: Path = FACT_CRYPTO / "_state" / "raw_fuller_units.parquet"


def emit_day_source() -> dict:
    r"""产出 **B1 的单一真源** `fact\crypto\_state\day_source.parquet`（规格 §1）。

    为什么必须有它（规格原话）：v2 业务层要加 `src` / `rebuildable` / `is_gap` 三列，而这三个
    事实**只有事实层知道**（每个 (天,档) 的 `_meta.source_kind` 与差异账本的 kind）。让重建器
    去翻 22,949 个 `_meta.json` 既慢又容易判歪 ⇒ 这里**一次性摊平**成一张小表，重建器 JOIN 它。
    🔴 口径**只在这里判一次**（"可重建"口径变了就重生成这张表，不许在重建器里二次判断）。

    列（与规格 §1 逐列同名同型）：
        dataset VARCHAR · freq VARCHAR · day DATE · source_kind VARCHAR ·
        rebuildable BOOLEAN · conflict_kind VARCHAR（空 = 无差异）
    重建器侧的映射（写进规格，免得两边各猜）：`src = 'raw' if source_kind=='raw' else 'baseline'`。

    自洽断言（不通过就 rc=1，绝不写半张表）：
      ① 行数 == **期望清单 ∪ 事实层现有单元**的单元数（2026-11-10 起；此前只等于期望清单
         —— 那条口径会让"只存在于 v2、冻结旧库没有"的事实层单元永远进不了台账，
         详见下面 `_want_units` 那段注释）；② `source_kind` 非空率 100%；
      ③ `conflict_kind` 非空行数 == 差异账本条数；④ 每个单元的 `rebuildable` 与 `_meta` 逐值相等。
    """
    try:
        inv = json.loads(INVENTORY_PATH.read_text(encoding="utf-8"))
    except Exception as e:                                       # noqa: BLE001
        raise SystemExit(f"期望清单读不到（{INVENTORY_PATH}）：{e} —— 先跑 --plan 定版")
    try:
        cdoc = json.loads(CONFLICT_PATH.read_text(encoding="utf-8"))
        citems = cdoc.get("items") or []
    except Exception:                                            # noqa: BLE001
        citems = []
    ckind = {(it.get("dataset"), it.get("freq") or "", it.get("day")): str(it.get("kind") or "")
             for it in citems}
    # 「原始层覆盖到的 (ds,fq,day)」—— 从**原始层窗口缓存**（`--plan` 写的）取，
    # 只用来区分 `source_skipped`（当天根本没分片）与 `raw_short`（有分片但不够）。
    _raw_covered: set[tuple[str, str, str]] = set()
    try:
        _pc = json.loads((STATE_DIR / "加密事实层_原始层窗口.json").read_text(encoding="utf-8"))
        _groups = _pc.get("groups") or {}
        _it = _groups.items() if isinstance(_groups, dict) else enumerate(_groups)
        for _k, _g in _it:
            _ds2, _fq2 = _g.get("dataset"), _g.get("freq") or ""
            for _files in (_g.get("idents") or {}).values():
                for _f in (_files or []):
                    _s2, _e2 = _f.get("s"), _f.get("e")
                    if not (_s2 and _e2):
                        continue
                    _d0 = _dt.date.fromisoformat(str(_s2)[:10])
                    _d1 = _dt.date.fromisoformat(str(_e2)[:10])
                    while _d0 <= _d1:
                        _raw_covered.add((_ds2, _fq2, _d0.isoformat()))
                        _d0 += _dt.timedelta(days=1)
    except FileNotFoundError:
        # 唯一合法的"没有"：`--plan` 还没写过窗口缓存（首次跑）。**其余异常一律不许静默**。
        print("  ⚠ 原始层窗口缓存不存在（先跑 --plan）⇒ _raw_covered 为空，"
              "本轮的「有分片但不够」都会退化成 source_skipped", file=sys.stderr)
    except Exception as e:                                        # noqa: BLE001
        # 2026-10-29 会话接手：这里原来是裸 `except: pass` —— 正是本文件开头那条纪律的反面样本
        # （`_dt` 未定义被吞 ⇒ `_raw_covered` 恒空 ⇒ 第六类分类永不生成，而所有判据仍全绿）。
        print(f"  ⚠ 解析原始层窗口缓存失败（{type(e).__name__}: {e}）⇒ "
              f"_raw_covered 为空，与 source_skipped 的区分不可信，请先修缓存/代码",
              file=sys.stderr)
    # W1b / W2 的两侧集合（**同一份原始层窗口缓存**算出，不额外扫盘）：
    #   `_raw_ok_syms[(ds,fq,day)]` = 该日**有完整分片**（非 partial 且覆盖该日）的标的集合；
    #   `_base_syms[(ds,fq,day)]`   = 该日**基线有行**的标的集合（由 `lake_inventory` 的逐日行数
    #     推不出标的集，这里用「基线行数 > 0」近似 —— 只用于 W1b 的差集规模，不做逐值断言）。
    _raw_ok_syms: dict[tuple[str, str, str], set] = {}
    _base_syms: dict[tuple[str, str, str], set] = {}
    try:
        for _k, _g in (_it if isinstance(_groups, dict) else dict(enumerate(_groups)).items()):
            _ds2, _fq2 = _g.get("dataset"), _g.get("freq") or ""
            for _name, _files in (_g.get("idents") or {}).items():
                _sym2 = str(_name).split(".")[0]
                for _f in (_files or []):
                    _s2, _e2 = _f.get("s"), _f.get("e")
                    if not (_s2 and _e2) or _f.get("partial"):
                        continue
                    _rso = _raw_ok_syms.setdefault((_ds2, _fq2, str(_s2)[:10]), set())
                    # 覆盖区间内每一天都算该标的"有完整分片"
                    from datetime import date as _dc, timedelta as _tdc
                    _d0 = _dc.fromisoformat(str(_s2)[:10])
                    _d1 = _dc.fromisoformat(str(_e2)[:10])
                    while _d0 <= _d1:
                        _raw_ok_syms.setdefault((_ds2, _fq2, _d0.isoformat()), set()).add(_sym2)
                        _d0 += _tdc(days=1)
    except Exception as _ex:                                     # noqa: BLE001
        log(f"  ⚠️ W1b 集合构建失败（{type(_ex).__name__}: {str(_ex)[:80]}）"
            f" ⇒ raw_only_in_short_unit 记为 0（**不静默**：本条日志就是痕迹）")
    rows, miss_meta, bad_reb = [], [], []
    # 🔴 **2026-11-10（持久化修复，Lead 拍板）**：台账的覆盖集合 =
    #    **期望清单 `expected_days` ∪ 事实层现有单元**。
    #
    #    为什么必须扩（实测事故）：期望清单的 `lake_days` 来自 `resolve_baseline_lake()`，
    #    而日更 b2（`--plan --refresh-inventory`，**不传 `--baseline-lake`**）解析到的是
    #    **冻结旧库** `_old_ducklake_crypto_20261028` ⇒ 任何"只存在于 v2、冻结旧库没有"的
    #    事实层单元都不在期望集合里 ⇒ **台账缺行** ⇒ 那些日子一旦要 `--load-day` 或走灾备
    #    "回拷 + 重建业务层"，就会撞 `加密重建.py` 的 B1 门禁「质量标记缺失」**整单元回滚**
    #    ⇒ **重建链断在那一格**（老板 2026-10-18 定的"业务层必须能从原始层+事实层重建"
    #    在这 6 个 metrics 单元上不成立）。
    #    台账的语义本来就是"**事实层有什么**的一次性摊平"（见本函数 docstring 第 1 段），
    #    所以它的定义域**应当**是事实层，而不是某一份会过期的清单。
    #
    #    ⚠️ **这不是放宽**：写进去的 `rebuildable` 仍逐值来自该单元的 `_meta`
    #       （与 `source_kind` 不一致照样 `bad_reb` 判红），`conflict_kind` 仍只来自差异账本；
    #       自洽断言 ① 只把"期望数"换成"期望 ∪ 事实层的单元数"——**仍是精确等式**，
    #       少写一个单元照样红。
    _want_units: set = set()
    for _g in inv.get("groups", []):
        _ds0, _fq0 = _g.get("dataset"), _g.get("freq") or ""
        for _d0 in (_g.get("expected_days") or []):
            _want_units.add((_ds0, _fq0, str(_d0)))
    _n_expected_only = len(_want_units)
    try:
        _fact_units = set(_iter_units())
    except Exception as _e:                                       # noqa: BLE001
        # 扫不出事实层 = 不知道"事实层有什么" ⇒ 拒绝产出半张台账（fail-closed）
        raise SystemExit(f"事实层单元扫描失败（{type(_e).__name__}: {_e}）"
                         f" ⇒ 拒绝产出 day_source（半张台账比没有更危险）")
    _extra = sorted(_fact_units - _want_units)
    _want_units |= _fact_units
    if _extra:
        log(f"  台账补充 {len(_extra)} 个「期望清单之外」的事实层单元"
            f"（清单口径过期；首个 {_extra[0][0]}/{_extra[0][1] or '-'}/{_extra[0][2]}）"
            f" —— 不补它们，这些日子的 --load-day / 灾备重建会撞 B1 门禁")
    for ds, fq, day in sorted(_want_units):
        if True:                              # 保留原缩进层级（下面整段是同一作用域）
            doc = _meta_doc(ds, fq, day)
            if doc is None:
                miss_meta.append(f"{ds}/{fq or '-'}/{day}")
                continue
            sk = str(doc.get("source_kind") or "")
            rb = bool(doc.get("rebuildable"))
            if rb != (sk == "raw"):
                bad_reb.append(f"{ds}/{fq or '-'}/{day}: {sk}/{rb}")
            _ck = ckind.get((ds, fq, day), "")
            # 🔴 第四类 `source_never_had`（Lead 2026-10-30 批）：
            #    半夜全量实测：`rebuildable=False` 且 kind 空 = **14,911** 条，其中 **14,873 在
            #    2026-10-13 之前** —— 原始层 10-13 才上线，那些日子**源侧从来没有过**（funding 2019 那批
            #    是典型）。它们不该有"冲突"，只该有"历史上就没有"这个事实。
            #    ⇒ 历史盲区与我们的 bug 从此分开：空值从 14,911 降到 **38**（10-13 之后仍需逐条交代的洞）。
            #    ⚠️ **不是放宽**：`rebuildable=False` 必须落进四类之一（F11 判红空值），
            #       `raw_short` / `raw_half_shard` / `raw_only` / `source_never_had`。
            if not _ck and not rb and str(day) < RAW_LAYER_START:
                _ck = "source_never_had"
            elif not _ck and not rb:
                # 第五类 `source_skipped`（Lead 2026-10-30 批）：
                #   原始层 **2026-10-13 之后** 仍 `rebuildable=False` 且账本无差异条目 ⇒ 只有两种：
                #     · 原始层**根本没有**覆盖该日的分片 ⇒ **`source_skipped`**（上线后某天源侧没取，
                #       不是历史盲区、也不是"取过但不够"）；
                #     · 有分片覆盖但行数不如旧库 ⇒ `raw_short`。
                #   ⚠️ 这一类**不许塞 accepted**（accepted 只能老板签字），必须按实情归。
                # 🔴 2026-10-29（F9 根修）：**不再拿 `_raw_covered` 编 `raw_short`**。
                #    实测 `kline/5m` 的 10-13/14/15：`_raw_covered`（来自 `--plan` 按文件
                #    `cover` 字段写的**声称**窗口）说有覆盖，而重做时 `raw_replay_units`
                #    （按 `.meta.chunks[*].params` 的**真实**请求窗口）返回 `missing`
                #    ⇒ 解析 0 行 ⇒ 不进落盘循环 ⇒ 账本没条目 ⇒ 与 day_source 对不上（F9 红）。
                #    `raw_short` 的语义是「有但**不全** ⇒ 可重取」，那需要**证据**；
                #    只有"文件说盖过"不构成证据。⇒ 归 `source_skipped`（更诚实），并发 WARN。
                if (ds, fq, str(day)) in _raw_covered:
                    print(f"  ⚠ {ds}/{fq or '-'}/{day}：原始层窗口缓存声称覆盖，但账本无差异条目"
                          f" ⇒ 归 source_skipped（账本可能漏，需重做该单元）", file=sys.stderr)
                _ck = "source_skipped"
            # 第六类 `source_window_expired`（Lead 2026-10-30 批准）：
            #   `raw_short` 的语义是「原始层有但不全 ⇒ **可重取**」；但源侧只保留 ~30 天
            #   （crypto 30 天窗口）⇒ **早于「今天 − 30 天」的 `raw_short` 永远等不到窗口**。
            #   把它们继续挂在 `raw_short` 下 = **永久的假希望**（看起来可重取，实际不可救）。
            #   ⇒ 判据写死在代码里：`kind == raw_short 且 day < 今天 − 30 天` ⇒ `source_window_expired`。
            #   ⚠️ 边界用"源侧保留窗口"，**不用**原始层上线日（10-13）—— 两者是不同的事。
            if _ck == "raw_short":
                # ⚠️ 本地导入（模块级没有 `_dt` 别名 —— 2026-10-30 实测：原来写成 `_dt.…` 被
                #    `except: pass` 静默吞掉，第六类一个都没生成。教训：**except 里不许只 pass**，
                #    要么记日志、要么让它响）。
                from datetime import date as _date_cls, timedelta as _td_cls
                _cut = _date_cls.today() - _td_cls(days=SOURCE_RETENTION_DAYS)
                if _date_cls.fromisoformat(str(day)[:10]) < _cut:
                    _ck = "source_window_expired"
            # `raw_only_in_short_unit`（Lead 2026-10-30 批）：`raw_short` 单元里
            # **「原始层有完整分片、但基线没有该标的」** 的标的数 —— 那是「整份保留基线」
            # 政策的**已知代价**（实测 09-29：klines 1 / funding 2 / OI 2）。
            # 它**不是缺陷**，所以单独一列登记（就像 `source_never_had` 把"事实"与"缺陷"分开），
            # 由 W2 判据监控它的规模（> 10 ⇒ 黄，说明代价在扩大、该重评估"合并"方案）。
            # ⚠️ **暂记 0**（2026-10-30 自纠）：`raw_only_in_short_unit` 需要**基线逐日标的集合**，
            #    而 `emit_day_source` 手里只有"基线逐日**行数**"（`lake_inventory`），没有标的集
            #    ⇒ 第一版只算了 `raw_ok − ∅` = 原始层全部标的（实测总 39,457，明显错），**已回退**。
            #    ⇒ 真要这个数：由 `工作区\加密业务层重建_20261028\dev-fact_raw_family_audit.py --cross`
            #      的 W1b 一栏给（它对基线有访问权）；或为「重取窗口内 112 个单元」单独扫基线标的集。
            #    **不发布会误导的指标** —— 宁可空着并写清怎么算。
            _rso = 0
            rows.append((ds, fq, day, sk, rb, _ck, _rso))
    if miss_meta:
        raise SystemExit(f"有 {len(miss_meta)} 个单元缺 _meta（{miss_meta[:5]}）⇒ 拒绝产出 day_source")
    if bad_reb:
        raise SystemExit(f"有 {len(bad_reb)} 个单元 rebuildable 与 source_kind 不一致"
                         f"（{bad_reb[:5]}）⇒ 拒绝产出 day_source")
    import pandas as pd
    df = pd.DataFrame(rows, columns=["dataset", "freq", "day", "source_kind",
                                     "rebuildable", "conflict_kind",
                                     "raw_only_in_short_unit"])
    df["day"] = pd.to_datetime(df["day"]).dt.date
    # 🔴 2026-11-10（Lead 批 B）：**`emitted_at` = 这本账的产出时刻**，供自检判"陈旧"。
    #    起因（实测）：`day_source` 是 17:29 的快照，`source_conflicts.json` 21:17 才更新
    #    ⇒ 27 个单元停在默认归类 `source_never_had`（其中 19 个其实是 `raw_half_shard`），
    #    而**陈旧得看不出来**（它有 source_kind/conflict_kind，看着像事实判定）。
    #    判据 = `_daysource_stale_problem()`：`emitted_at` 必须 ≥ `source_conflicts.generated_at`。
    _emit_at = _now()
    df["emitted_at"] = _emit_at
    import duckdb
    DUCK_SPILL.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute("SET threads=4")
    con.execute("SET memory_limit='4GB'")
    con.execute(f"SET temp_directory='{DUCK_SPILL.as_posix()}'")
    con.register("_ds_df", df)
    DAY_SOURCE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = DAY_SOURCE_PATH.with_suffix(".parquet.tmp")
    con.execute(f"COPY (SELECT * FROM _ds_df ORDER BY dataset, freq, day) TO '{_q(tmp)}' "
                f"(FORMAT parquet, COMPRESSION zstd)")
    n_file = int(con.execute(f"SELECT count(*) FROM read_parquet('{_q(tmp)}')").fetchone()[0])
    check = {"rows": n_file, "expected": len(rows),
             "sk_nonnull": int(con.execute(
                 f"SELECT count(*) FROM read_parquet('{_q(tmp)}') "
                 f"WHERE source_kind IS NOT NULL AND source_kind <> ''").fetchone()[0]),
             "conflict_rows": int(con.execute(
                 f"SELECT count(*) FROM read_parquet('{_q(tmp)}') "
                 f"WHERE conflict_kind IS NOT NULL AND conflict_kind <> ''").fetchone()[0]),
             "ledger_items": len(citems)}
    by_kind = {r[0]: int(r[1]) for r in con.execute(
        f"SELECT source_kind, count(*) FROM read_parquet('{_q(tmp)}') GROUP BY 1").fetchall()}
    ck = {r[0]: int(r[1]) for r in con.execute(
        f"SELECT conflict_kind, count(*) FROM read_parquet('{_q(tmp)}') "
        f"WHERE conflict_kind <> '' GROUP BY 1").fetchall()}
    con.close()
    os.replace(tmp, DAY_SOURCE_PATH)
    problems = []
    if check["rows"] != check["expected"]:
        problems.append(f"行数 {check['rows']} ≠ 期望 {check['expected']}")
    if check["sk_nonnull"] != check["rows"]:
        problems.append(f"source_kind 非空 {check['sk_nonnull']} ≠ {check['rows']}（要求 100%）")
    # 🔴 断言③ 必须**排除 `source_never_had`**（Lead 2026-10-30）：
    #    它不是"差异"，而是"源侧从来没有"这一**事实标注**（14,873 条历史盲区），
    #    账本里当然没有对应条目。若不排除，这条断言会把正确的分类判成不一致。
    # ⚠️ `source_never_had`（历史盲区）与 `source_skipped`（上线后源侧没取）都**不是差异条目**
    #    —— 它们是"这件事为什么建不了"的**事实标注**，账本里本就没有对应条目。
    # ⚠️ 只减**账本里没有对应条目**的两类：`source_never_had`（历史盲区）与 `source_skipped`
    #    （上线后源侧没取）。`source_window_expired` **不减** —— 它是 `raw_short` 的**再分类**
    #    （账本里仍有那条 raw_short 条目），减掉就会把恒等式打破（2026-10-30 实测：差 306）。
    _never = ck.get("source_never_had", 0) + ck.get("source_skipped", 0)
    # 🔴 断言③b（2026-10-29，生产就绪轮实测）：恒等式还会差一类 —— **「账本无据的 raw_short」**。
    #    现场：重做只覆盖 10-19~10-28，而 `_purge_stale` 会把"该 (档,日) 已不在可重建区"的账本
    #    条目剔除（口径：原始层不可用 ⇒ 条目是孤儿）。于是 10-13~10-16 的 19 个 kline 单元
    #    在账本里**没有条目**，而它们 `source_kind=lake_baseline` + day≥上线日 ⇒ 按分类规则
    #    仍归 `raw_short`（"原始层声称有覆盖、但建不出来"）。
    #    ⇒ 这两句都是对的，恒等式少了一项。**不能靠放宽断言解决**（那会让真漂移也过），
    #    做法 = 把它算成**第三类事实标注**并**棘轮化**：存量 ≤ `_NO_LEDGER_MAX`，新增即红。
    #    存量 19 的来历：`工作区\加密生产就绪_20261029\` 里 10-13~10-16 的 15m/1d/30m 等单元
    #    （原始层分片在过滤口径下不可用 ⇒ 只能靠基线 ⇒ 永远不会有账本条目）。
    _NO_LEDGER_MAX = 19
    _no_ledger = (check["conflict_rows"] - _never) - check["ledger_items"]
    if _no_ledger > _NO_LEDGER_MAX:
        problems.append(
            f"conflict_kind 非空 {check['conflict_rows']} − 事实标注 {_never} = "
            f"{check['conflict_rows'] - _never}，账本 {check['ledger_items']} 条 ⇒ "
            f"**账本无据的差异 {_no_ledger} 条 > 存量上限 {_NO_LEDGER_MAX}**"
            f"（新增了！要么重做那些单元让账本有据，要么说明为什么它建不出来）")
    elif _no_ledger > 0:
        log(f"  ⚠️ 账本无据的差异 {_no_ledger} 条（存量上限 {_NO_LEDGER_MAX}）"
            f"—— 这些单元原始层不可用、只能靠基线，账本里本就没有条目（不是漂移）")
    out = {"path": str(DAY_SOURCE_PATH), **check, "by_source_kind": by_kind,
           "by_conflict_kind": ck, "problems": problems,
           "sha256": file_sha256(DAY_SOURCE_PATH),
           "bytes": DAY_SOURCE_PATH.stat().st_size}
    log(f"day_source → {DAY_SOURCE_PATH}")
    log(f"  行 {check['rows']}（期望 {check['expected']} = 清单 {_n_expected_only} + "
        f"清单外事实层单元 {len(_extra)}）｜source_kind {by_kind}｜"
        f"conflict_kind {ck}（账本 {check['ledger_items']} 条）｜"
        f"{out['bytes'] / 1024:.0f} KB")
    if problems:
        raise SystemExit("day_source 自洽断言不过：" + "；".join(problems))
    # 顺带落"上界取值快照"：**判据 F6 拿它跟物理最大对拍**（上界被调小 = 会跳过本来能赢的日子 ⇒ 必须红）
    _E = None
    try:
        _E = _raw_engine()          # 只为 `bars_per_day()`
    except Exception:                                            # noqa: BLE001
        pass
    ub = {"kline": {f: _raw_upper_bound("kline", f, 1, "1h", _E) if _E else None
                    for f in FREQS},
          "funding": _raw_upper_bound("funding", "", 1, "1h", _E),
          "stats_1h": _raw_upper_bound("open_interest", "", 1, "1h", _E),
          "stats_5m": _raw_upper_bound("open_interest", "", 1, "5m", _E),
          "note": ("per-unit（1 个 ident）一天的**物理最大**行数上界；跳过判据 = "
                   "ident 数 × 本表值 < 旧库该日行数。**只许取物理最大，调小即判据 F6 红**"),
          "tool_version": TOOL_VERSION}
    atomic_write_json(UPPER_BOUND_PATH, ub)
    out["upper_bound_path"] = str(UPPER_BOUND_PATH)
    return out


#: 各表的**联接粒度键**（A1b 的双向账必须按业务层真实唯一键联，不许只用 symbol+时刻）
JOIN_KEY = {
    "kline": ("symbol", "ts"),
    "funding": ("symbol", "funding_time"),
    "open_interest": ("symbol", "ts"),
    "long_short": ("symbol", "kind", "ts"),   # 🔴 三 kind 同日并存：只用 (symbol,ts) 会有 ~283 行粒度差
    "taker_ratio": ("symbol", "ts"),
    "metrics_5m": ("symbol", "period", "ts"),
}


def emit_raw_fuller() -> dict:
    r"""产出 **A1b 的正式交付物** `fact\crypto\_state\raw_fuller_units.parquet`。

    背景（Lead 2026-10-28 拍板 A1 三层判据）：事实层比旧库多出来的行全在 `raw_fuller` 单元里，
    但**同一单元里 raw 也会少行**（"raw 版不是严格超集"）。所以每个 `raw_fuller` 单元必须
    同时给出 **(多出 p, 缺少 m)** 两个数 + 各自涉及的标的数 + 原因，A1b 逐个点名。

    列：`dataset, freq, day, plus_rows, minus_rows, plus_symbols, minus_symbols,
        zero_vol_plus, reason`（另附 `lake_rows / raw_rows_ledger / net_check` 便于对账）
      · 联接粒度 = `JOIN_KEY[dataset]`（`long_short` 必须带 `kind`）；
      · `zero_vol_plus` 只对 kline 有定义（其余表写 `null`，写 0 就是假数）；
      · `reason` 用人话写清"为什么这天既多又少"。

    自洽断言（不过就 rc=1）：逐单元 `(p - m) == (账本 raw_rows - lake_rows)`；
    **A1c**：`Σ(p - m) == 事实层总行数 - 旧库总行数`。
    """
    try:
        cdoc = json.loads(CONFLICT_PATH.read_text(encoding="utf-8"))
        items = [it for it in (cdoc.get("items") or []) if it.get("kind") == "raw_fuller"]
    except Exception as e:                                       # noqa: BLE001
        raise SystemExit(f"差异账本读不到（{CONFLICT_PATH}）：{e}")
    if not items:
        raise SystemExit("差异账本里没有 raw_fuller 条目 —— 无事可做（先跑 --from-raw）")
    con = connect_lake()
    rows = []
    t0 = time.time()
    for it in items:
        ds, fq, day = it["dataset"], it["freq"] or "", it["day"]
        p = fact_path(ds, fq, day)
        spec = DATASETS[ds]
        dcol = spec["day_col"]
        key = JOIN_KEY[ds]
        nxt = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
        where = f"{dcol} >= TIMESTAMP '{day} 00:00:00' AND {dcol} < TIMESTAMP '{nxt} 00:00:00'"
        params: list = []
        if spec["freq_layer"]:
            where = "freq = ? AND " + where
            params = [fq]
        on = " AND ".join(f"l.{c} = f.{c}" for c in key)
        pq = _q(p)
        plus = con.execute(
            f"WITH f AS (SELECT * FROM read_parquet('{pq}')), "
            f"l AS (SELECT {', '.join(key)} FROM {ds} WHERE {where}) "
            f"SELECT f.* FROM f ANTI JOIN l ON {on}", params).fetchall()
        minus = con.execute(
            f"WITH f AS (SELECT {', '.join(key)} FROM read_parquet('{pq}')), "
            f"l AS (SELECT {', '.join(key)} FROM {ds} WHERE {where}) "
            f"SELECT l.* FROM l ANTI JOIN f ON {on}", params).fetchall()
        n_plus, n_minus = len(plus), len(minus)
        sym_i = key.index("symbol")
        plus_syms = {r[sym_i] for r in plus}
        minus_syms = {r[sym_i] for r in minus}
        zero_plus = None
        if ds == "kline":
            cols = list(spec["cols"])
            vi, qi = cols.index("volume"), cols.index("quote_volume")
            zero_plus = sum(1 for r in plus
                            if float(r[vi] or 0) == 0.0 and float(r[qi] or 0) == 0.0)
        lake_n = int(it.get("lake_rows") or 0)
        raw_n = int(it.get("raw_rows") or 0)
        if n_minus == 0:
            reason = (f"raw 侧为该日**超集**：多出 {n_plus:,} 行（其中 {len(plus_syms)} 只标的是"
                      f"库内该日完全没有的），0 行缺失")
        else:
            reason = (f"raw 侧**结构不全**：多出 {n_plus:,} 行（{len(plus_syms)} 只整天缺的标的）、"
                      f"又缺 {n_minus:,} 行（{len(minus_syms)} 只库内有而 raw 版没有）；"
                      f"根因 = 原始层分片覆盖不齐（REST 逐日窗口 + 归档 CSV 混合；"
                      f"当日未收线/分片截断的标的留在库内那一份上）")
        rows.append({"dataset": ds, "freq": fq, "day": day,
                     "plus_rows": n_plus, "minus_rows": n_minus,
                     "plus_symbols": len(plus_syms), "minus_symbols": len(minus_syms),
                     "zero_vol_plus": zero_plus,
                     "lake_rows": lake_n, "raw_rows_ledger": raw_n,
                     "net_check": (n_plus - n_minus) == (raw_n - lake_n),
                     "reason": reason})
        log(f"  {ds:14s} {fq or '-':4s} {day}  p={n_plus:7d} m={n_minus:6d}"
            f"  标的 +{len(plus_syms):4d}/-{len(minus_syms):4d}"
            f"  零量 {('null' if zero_plus is None else str(zero_plus))}"
            f"  net_check={rows[-1]['net_check']}")
    import pandas as pd
    df = pd.DataFrame(rows)
    df["day"] = pd.to_datetime(df["day"]).dt.date
    stage = connect_stage()
    stage.register("_rf_df", df)
    RAW_FULLER_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = RAW_FULLER_PATH.with_suffix(".parquet.tmp")
    stage.execute(f"COPY (SELECT * FROM _rf_df ORDER BY dataset, freq, day) TO '{_q(tmp)}' "
                  f"(FORMAT parquet, COMPRESSION zstd)")
    stage.close()
    os.replace(tmp, RAW_FULLER_PATH)
    tot_plus = sum(r["plus_rows"] for r in rows)
    tot_minus = sum(r["minus_rows"] for r in rows)
    bad_net = [r for r in rows if not r["net_check"]]
    # 🔴 **full_scan_diff**（Lead 2026-10-30 第 ② 次「账本当全集」的对策）：
    #    事实层总行数**从磁盘逐单元读 `_meta.rows`**，**不许**用 `进度台账`/`期望清单`/差异账本
    #    这些"缓存或只记差异"的东西。理由（实测两次）：
    #      · 账本只记**有差异**的单元 ⇒ 拿它求和永远不是全集（差 195,383 那次）；
    #      · 进度台账只在 `--rebuild-progress` 时刷新 ⇒ 重跑后是**旧数**（差 4,407 这次）。
    #    这条纪律与 V8（`--verify`）同源：**A1 只有一个算法，全表全库扫**。
    fact_total = 0
    for _u in _iter_units():
        _doc = _meta_doc(_u[0], _u[1] or "", _u[2])
        if _doc:
            fact_total += int(_doc.get("rows") or 0)
    lake_total = sum(int(v or 0) for v in lake_inventory(con).values())
    # A1c 的恒等式必须**多带一项**：`raw_only` 单元（旧库压根没有这个单元 ⇒ 不属于 66 个
    # raw_fuller，但它们整份行数都是"多出来的"）。漏掉这项 A1c 永远差 8,358 行（= 3 个
    # raw_only 单元的行数，2026-10-28 自检当场抓到）：
    #      Σ(p−m)[raw_fuller] + Σ(rows)[raw_only] == 事实层总行数 − 旧库总行数
    raw_only_rows = 0
    for it in (cdoc.get("items") or []):
        if it.get("kind") != "raw_only":
            continue
        doc = _meta_doc(it["dataset"], it.get("freq") or "", it["day"]) or {}
        raw_only_rows += int(doc.get("rows") or 0)
    _left = tot_plus - tot_minus + raw_only_rows
    _right = fact_total - lake_total
    _resid = _right - _left
    # 容差 1000 行（与 `--verify` 的 V8 完全同一口径）：既不放水也不追 3 行级的抖动 ——
    # **验收基准是这条不等式，不是任何一个具体数字**（Lead 2026-10-30 明确纠正）。
    a1c = abs(_resid) <= 1000
    out = {"path": str(RAW_FULLER_PATH), "units": len(rows),
           "plus_rows": tot_plus, "minus_rows": tot_minus, "net": tot_plus - tot_minus,
           "fact_total": fact_total, "lake_total": lake_total,
           "fact_minus_lake": _right, "a1c_left": _left, "a1c_residual": _resid, "a1c_ok": a1c,
           "raw_only_rows": raw_only_rows,
           "a1c_identity": "Σ(p-m)[raw_fuller] + Σ(rows)[raw_only] == 事实层总行数 - 旧库总行数",
           "net_check_failed": [f"{r['dataset']}/{r['freq'] or '-'}/{r['day']}" for r in bad_net],
           "zero_vol_plus": sum(r["zero_vol_plus"] or 0 for r in rows),
           "units_with_minus": sum(1 for r in rows if r["minus_rows"] > 0),
           "elapsed_s": round(time.time() - t0, 1),
           "sha256": file_sha256(RAW_FULLER_PATH)}
    log(f"raw_fuller_units → {RAW_FULLER_PATH}")
    log(f"  {len(rows)} 单元｜Σ+ {tot_plus:,} / Σ- {tot_minus:,} / 净 {tot_plus - tot_minus:,}"
        f" + raw_only {raw_only_rows:,} = {tot_plus - tot_minus + raw_only_rows:,}"
        f"｜事实层-旧库 = {_right:,}（全库扫）｜A1c 残差 {_resid:+,} ⇒ **A1c {'PASS' if a1c else 'FAIL'}**"
        f"｜net_check 不符 {len(bad_net)} 个｜有缺失的单元 {out['units_with_minus']} 个")
    if bad_net or not a1c:
        raise SystemExit("A1b/A1c 自洽断言不过：" + json.dumps(
            {"net_check_failed": out["net_check_failed"][:5], "a1c_ok": a1c}, ensure_ascii=False))
    return out


def rebuild_progress() -> dict:
    """**从磁盘上的 `_meta` 重建进度台账**（并发跑的善后路径，2026-10-28 实测踩到）。

    🔴 为什么需要：`_state\加密事实层进度.json` 是**单进程**台账 —— 两个进程同时写事实层时，
    各自在内存里持一份全量 `units` 并整文件覆盖，**后写的那份会把另一个进程的记录冲掉**
    （实测：先跑 `--from-lake`、并发跑 `--from-raw --datasets funding`，台账里 1,876 个 raw
    单元的记录被 from-lake 的整文件覆盖抹掉，而**磁盘上的文件是对的**）。
    ⇒ 事实层的真值永远是"文件 + `_meta`"；台账是给人看的。**两个进程不要同时写同一批单元。**
    """
    prog = {"schema": 1, "tool": TOOL_VERSION, "started_at": _now(), "updated_at": _now(),
            "units": {}, "runs": []}
    stats: dict[str, int] = {}
    rows: dict[str, int] = {}
    bad = []
    for ds, fq, day in _iter_units():
        doc = _meta_doc(ds, fq, day)
        if not doc or not isinstance(doc.get("rows"), int):
            bad.append(f"{ds}/{fq or '-'}/{day}")
            continue
        k = str(doc.get("source_kind"))
        stats[k] = stats.get(k, 0) + 1
        rows[k] = rows.get(k, 0) + int(doc["rows"])
        prog["units"][unit_key((ds, fq, day))] = {
            "rows": int(doc["rows"]), "sha256": str(doc.get("sha256") or ""),
            "source_kind": k, "at": str(doc.get("generated_at") or "")}
    save_progress(prog)
    out = {"units": len(prog["units"]), "by_kind": stats, "rows_by_kind": rows,
           "rows": sum(rows.values()), "bad_meta": bad[:5], "bad_count": len(bad)}
    log(f"进度台账已按磁盘重建：{len(prog['units'])} 单元｜{stats}｜"
        f"行 {sum(rows.values()):,}｜坏 meta {len(bad)}")
    return out


def main(argv: list) -> int:
    t0 = time.time()
    opts = parse_args(argv)
    if "--check-daysource" in argv:
        # 🔴 2026-11-10（Lead 批 B）：`day_source` **陈旧判据**的判红入口。
        #    判据 = `day_source.emitted_at` 必须 ≥ `source_conflicts.generated_at`。
        #    起因（实测）：day_source 写于 17:29、冲突账本 21:17 才更新 ⇒ 27 个单元停在
        #    默认归类 `source_never_had`（19 个其实是 `raw_half_shard`），而"陈旧得看不出来"。
        #    ⇒ 任何门禁/巡检都可以直接调这一条：rc=1 就是红。
        _ds_at = None
        _cf_at = None
        try:
            import duckdb as _dd
            _c = _dd.connect()
            _c.execute("SET autoinstall_known_extensions=false; SET autoload_known_extensions=false")
            _ds_at = _c.execute(
                f"SELECT max(emitted_at) FROM read_parquet('{_q(DAY_SOURCE_PATH)}')").fetchone()[0]
            _c.close()
        except Exception as _e:                                  # noqa: BLE001
            _ds_at = None
            log(f"  ⚠️ 读 day_source.emitted_at 失败（{type(_e).__name__}: {str(_e)[:100]}）")
        try:
            _cf_at = (json.loads(CONFLICT_PATH.read_text(encoding="utf-8"))
                      .get("generated_at"))
        except Exception as _e:                                  # noqa: BLE001
            log(f"  ⚠️ 读 source_conflicts.generated_at 失败（{type(_e).__name__}）")
        _prob = _daysource_stale_problem(str(_ds_at) if _ds_at else None,
                                         str(_cf_at) if _cf_at else None)
        _emit(_prob is None, {"day_source_emitted_at": str(_ds_at) if _ds_at else None,
                              "source_conflicts_generated_at": str(_cf_at) if _cf_at else None,
                              "problem": _prob},
              code="" if _prob is None else "daysource_stale")
        return 0 if _prob is None else 1
    if opts.get("emit_raw_fuller"):
        d = emit_raw_fuller()
        _emit(True, {"raw_fuller_units": d})
        return 0
    if opts.get("emit_day_source"):
        d = emit_day_source()
        _emit(True, {"day_source": d})
        return 0
    if opts.get("rebuild_progress"):
        d = rebuild_progress()
        _emit(not d["bad_count"], {"rebuild_progress": d},
                  code="" if not d["bad_count"] else "bad_meta")
        return 0 if not d["bad_count"] else 1
    if opts.get("self_test"):
        rc = self_test()
        _emit(rc == 0, {"self_test": {"ok": rc == 0}},
                  code="" if rc == 0 else "self_test_failed")
        return rc
    act = [k for k in ("plan", "from_lake", "from_raw", "merge_vision", "verify",
                       "rebuild_progress", "emit_day_source", "emit_raw_fuller")
           if opts.get(k)][0]
    log(f"加密事实层 {TOOL_VERSION}｜动作 = {act}"
        + (f"｜日期过滤 {sorted(opts['days'])[:3]}…({len(opts['days'])} 天)"
           if opts.get("days") else ""))

    if act == "plan":
        con = connect_lake()
        doc = build_inventory(con, opts)
        _emit(True, {"inventory": {
            "path": str(INVENTORY_PATH), "version": doc["version"],
            "lake_units": doc["lake"]["units"], "lake_rows": doc["lake"]["rows"],
            "groups": [{"dataset": g["dataset"], "freq": g["freq"],
                        "lake_days": len(g["lake_days"]), "lake_rows": g["lake_rows"],
                        "raw_days": len(g["raw_days"]),
                        "raw_overlap": g["raw_overlap"], "raw_only": g["raw_only"],
                        "lake_only": g["lake_only"],
                        "partial_days": len(g["partial_days"]),
                        "expected_days": len(g["expected_days"])}
                       for g in doc["groups"]]}})
        return 0

    if act == "merge_vision":
        # 🔴 2026-11-11（DEF-20261111-17）：`--merge-vision` 在 2026-11-10 的 B10 提交
        #    （8439c91）里只登记了**动作名 / 参数 / 分支**，实现函数**从未落地** ——
        #    该分支一旦被选中就是 NameError（门禁「未定义名检查」2026-11-11 02:43 抓到）。
        #    B10 的合并写正解已由 `--from-raw --symbols` 承担（`_write_unit_meta` 在
        #    `_n_keep>0` 时降级成 `lake_baseline`/`rebuildable=False`），**不需要**独立动作。
        #    ⇒ 显式 fail-closed 成 bad_args（rc=2）：既不静默删选项、也不留 NameError。
        _emit(False, {"merge_vision": {"errors": [
            "not implemented: `--merge-vision` 从未实现；B10 合并写请用 "
            "`--from-raw --symbols`（保留本批之外标的，单元按 lake_baseline 降级）"]}},
              code="bad_args",
              msg="--merge-vision 未实现（B10 合并写走 --from-raw --symbols）")
        return 2

    if act == "verify":
        rep = verify(opts)
        _emit(rep["verdict"] != "FAIL",
                  {"verdict": rep["verdict"], "checks": rep["checks"],
                   "failed": rep["failed"], "warned": rep["warned"],
                   "elapsed_s": round(time.time() - t0, 1)})
        log(f"结论 {rep['verdict']}（FAIL {rep['failed']} / WARN {rep['warned']}）"
            f"｜耗时 {time.time() - t0:.1f}s")
        return 1 if rep["failed"] else 0

    mem_guard(opts)
    con = connect_lake()
    inv = lake_inventory(con)
    raw_cov: dict[tuple[str, str], set] = {}
    if act == "from_lake":
        pd = plan_days(raw_plan())
        raw_cov = {k: v["raw"] for k, v in pd.items()}
    prog = load_progress()
    #: 心跳的 `total` 恒 100（`done` 是**百分比**）—— 判据只关心"心跳是否新鲜"，
    #: 具体进度看 `_state\加密事实层进度.json`（逐单元）
    hb = None if opts.get("dry_run") else Heartbeat(100, argv)
    if hb is not None:
        hb.beat(0)
    try:
        if act == "from_lake":
            res = from_lake(con, opts, prog, hb, inv, raw_cov)
        else:
            res = from_raw(con, opts, prog, hb, inv)
    finally:
        if hb is not None:
            hb.close()
    prog.setdefault("runs", []).append({"at": _now(), "argv": argv, "act": act,
                                        "units": res.get("units"), "rows": res.get("rows"),
                                        "failed": len(res.get("failed") or [])})
    save_progress(prog)
    notify_backup()

    fails = res.get("failed") or []
    ok = not fails
    log(f"完成：单元 {res.get('units')}｜行 {res.get('rows'):,}｜跳过 {res.get('skipped')}"
        f"｜失败 {len(fails)}｜耗时 {time.time() - t0:.1f}s")
    if act == "from_raw":
        _un = res.get("raw_unservable") or {}
        log(f"  冲突点名：raw_only {res.get('raw_only')} / raw_fuller {res.get('raw_fuller')}"
            f" / raw_short {res.get('raw_short')}（保留基线）⇒ {CONFLICT_PATH}")
        log(f"  原始层**答不了**的 (日×档) {len(_un)} 个（分片截断/未收线；这些日只能靠基线）"
            + (f"：例如 {list(_un)[:3]}" if _un else ""))
    if fails:
        log(f"  ✗ 失败 {len(fails)} 条（前 5）：")
        for f in fails[:5]:
            log(f"    - {f}")
    if isinstance(res.get("failed"), list) and len(res["failed"]) > 20:
        res["failed_count"] = len(res["failed"])
        res["failed"] = res["failed"][:20] + [f"…另 {res['failed_count'] - 20} 条见 logs/进度台账"]
    if isinstance(res.get("raw_unservable"), dict):
        _u = res["raw_unservable"]
        res["raw_unservable"] = {"count": len(_u), "sample": list(_u)[:10]}
    _emit(ok, res, code="" if ok else "partial_fail",
              msg="" if ok else f"{len(fails)} 项失败（重跑自动重做）")
    return 0 if ok else 1


if __name__ == "__main__":
    from _cli import guard_argv as _guard
    _guard(_KNOWN_FLAGS, __doc__, value_flags=_VALUE_FLAGS, command=CMD,
           allow_positional=False)
    raise SystemExit(_LOG.run(main, sys.argv[1:]))
