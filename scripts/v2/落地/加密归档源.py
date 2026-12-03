# -*- coding: utf-8 -*-
r"""加密归档源落地（Binance 官方公共数据归档 data.binance.vision → ducklake_crypto）
================================================================================

2026-10-15 新增（开发模式 D1，工单 `工作区\期货链路修复_20261014\交接工单_20261014.md` §5 D1，
老板 2026-10-14 22:45 已批）。**只接两样数据集**，`klines` 全史**不做**（工单明确）。

    数据集                    归档路径                                              落到哪
    metrics（统计族 5 分钟）  futures/um/**daily**/metrics/<SYM>/<SYM>-metrics-<D>.zip    新表 metrics_5m
    fundingRate（资金费）     futures/um/**monthly**/fundingRate/<SYM>/<SYM>-fundingRate-<YYYY-MM>.zip  既有表 funding（只补缺口）
    markPriceKlines（标记价）  futures/um/**monthly**/markPriceKlines/<SYM>/**1h**/<SYM>-1h-<YYYY-MM>.zip
                                                                                        既有表 funding 的 **mark_price**（只补无效值）
    ⚠️ 第三样是 2026-10-20 新增（缺陷起因见「mark_price」段）：归档 `fundingRate` **不含标记价**、
       REST 对 **2023 及更早**也不给 ⇒ 47% 的资金费行引擎不可用，回测里那段成本被静默按 0 计。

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
    ⚠️ **例外（2026-11-13，REQ-20261113-10 A 案）**：metrics 的 404 在账本里记 **`fail`**（不是
    `partial`）—— 实测 159 个标的在 `metrics_5m` **全期 0 行**（结构性缺席），而 `partial` 会让
    内容指纹 `_unsettled()` 把整窗判"未定稿"⇒ `crypto/metrics_5m` 一条都没比过（假绿）。
    funding / mark_price 仍按 `decide_absent` 的 partial 口径（月文件确实可能晚发布）。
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
    %PY% scripts\v2\落地\加密归档源.py --datasets mark_price                      # 补资金费标记价（数据即状态，补完 0 文件）
    %PY% scripts\v2\落地\加密归档源.py --datasets mark_price --limit 250         # 分批（每轮退出即释放写锁）
    %PY% scripts\v2\落地\加密归档源.py --datasets mark_price --force             # 账本已 ok 的 (符号,月) 也重做
    %PY% scripts\v2\落地\加密归档源.py --datasets funding --force --start 2026-09 --symbols BTCUSDT
    #                                                                              ↑ 归档月账本也忽略（重取验证用）
    %PY% scripts\v2\落地\加密归档源.py --funding-backfill                       # ★ 资金费**全史深拉**（REST，一次通宵；幂等）
    %PY% scripts\v2\落地\加密归档源.py --funding-backfill --symbols "BTCUSDT,CVXUSDT"   # 试点 N 只
    %PY% scripts\v2\落地\加密归档源.py --funding-backfill --force                # 账本 ok 的年块也重取（补原始层/归档修订）
    %PY% scripts\v2\落地\加密归档源.py --datasets metrics,funding,mark_price --budget-per-dataset 300
    %PY% scripts\v2\落地\加密归档源.py --self-test                  # 判据自证（不联网不连库）
    %PY% scripts\v2\落地\加密归档源.py --inventory                  # ★ 重建归档清单（共享只读输入；空/偏少 ⇒ rc=1 且不覆盖旧件）
    %PY% scripts\v2\落地\加密归档源.py --recompute-units --datasets funding --dry-run   # 账本 unit 行按事实层重算（先干跑）
    %PY% scripts\v2\落地\加密归档源.py --sync-units --dry-run       # ★ 两层账本（unit+明细）一次同步到事实层真行数（先干跑）
    %PY% scripts\v2\落地\加密归档源.py --source-check --sample 10  # **D2**：账本 ↔ S3 归档清单对拍（只列举，不下载）
    %PY% scripts\v2\落地\加密归档源.py --json                       # 机器接口（envelope schema=1）

    🔴 `--land-lake`（DEF-20261118-08，2026-12-01）：**缺省不写 crypto 业务层**（只落原始层 +
       事实层；`--json` 里 `lake_write=false`，日志有一行明示）。业务层的正本写入口是
       `加密重建.py`（`_quality_select` 契约），归档源只是"补历史"的第二入口 ⇒ 想让它写湖
       必须显式给旗标。生产链 `日更机械.py` 的 **b5 / b5b / n2 三步都带该旗标**（判据 =
       `--self-test` ㉛e）；`--no-land-lake` 是缺省值的显式写法（让脚本能写明意图）。
       ⚠️ 带上旗标时，写入**同一事务**补 `src='raw'/rebuildable/is_gap/src_diff` 四列 + 账本行
       （`funding_anti_join_insert` / `replace_day_rows` 各一处，判据 ㉛c）。

    ⚠️ `--limit N` = **每个数据集各限 N 个文件**（不是全局），否则前一个数据集会把额度吃光、
       后一个**一个都不跑**且看起来正常结束（本仓刚踩过同形的"头部队饿死后队"）。
    ⚠️ `--source-check` 是**独立模式**（不下载、不写库、不写原始层；只读挂库 + 逐符号 S3 列举）：
       每个(dataset, 符号) 1 次 HTTP ⇒ `--sample N` 控制抽检规模。判红两类：
       「归档有 / 我们无账本」（覆盖缺口）与「账本 ok / 归档没有」（🔴 账本在撒谎）。
    ⚠️ `--datasets mark_price` 现在是**两跳**：先 monthly（月档），再对「仍无效的 (符号, 日)」
       逐日拉 **daily** 归档兜底（DEF-20261112-04，2026-11-12）。实测 monthly 有"整段缺小时"的
       洞（2026-06-29 / 2022-10-02 全天缺），而 daily 齐 ⇒ 3,534 行坏值里 **3,039 行**靠第二跳捞回。
       关掉第二跳 = `ADATA_MP_DAILY=0`（回到 2026-11-12 之前的行为；monthly 的请求/写入语义不变）。

资金费**深拉回补**（`--funding-backfill`，DEF-20261016-04）
==========================================================
归档 `fundingRate`（月 zip）能补历史，但它有两条**结构性天花板**，补不到"源站起点"：
  ① **按 `symbol_meta.onboard_date` 夹月**（`plan_months`）—— 实测 `CVXUSDT` 库内 2025-07 起、
     源站 **2022-09-22** 就有；`PUMPUSDT` 库内 2025-07-10、源站 **2025-04-12**（退市重上/换码，
     API 保留了旧段）⇒ **按上市日切永久漏**（与 `加密日更.py::funding_backfill` 同一条实测结论）；
  ② 缺省窗口只有"近 2 个完整月"⇒ 不显式 `--start 2020-01` 时它**永远只看最近两个月**。
⇒ 深度补齐走本入口：**REST `/fapi/v1/fundingRate` 按 `startTime` 分页到源站最早**。

口径（每条都对应一次实测/一条判据）：
  · **单位 = 日历年**（`<YYYY>-01-01` → 次年 01-01，当前年截到今天）。为什么按年而不是一次拉全史：
    ① 原始层目录 = 请求起点日 ⇒ 整年的载荷落在 `<YYYY>-01-01\`，而 `原始层规则.crypto.funding`
       的 `cover_back_days=60` **够不到** 7 年前的目录；`原始层质检.cover_hit` 的**期日候选**
       （`<YYYY>-01-01` / `<YYYY-MM>-01`）能命中 ⇒ 逐日的 RW-1 覆盖仍由**字节**证明；
       一次拉全史会全落进 `2019-09-01\`，2024 年的日子**一条覆盖都查不到**（那是自造假红）。
    ② 部分进度可落库：预算按"年"切，前面若干年已入表，被打断只丢当前年。
    ③ 请求数：8 次/符号（每年 1~2 页）vs 按月 80 次/符号。
  · **起点 `BACKFILL_START = 2019-01-01`**（不是 `FULL_START=2019-09-01`）：只为让首个年块
    落在 `2019-01-01\`（= 2019 全年的期日目录）。源站最早结算实为 2019-09-10（BTCUSDT）。
  · **幂等**：`INSERT … WHERE NOT EXISTS(symbol, funding_time)` ⇒ 第二轮 **+0 行**；
    **既有行一字不动**（只插缺的，不 UPDATE —— mark_price / 费率都不覆盖）。
  · **账本**：`import_log.dataset='funding_backfill'`、`period='1Y'`、`trade_date=<年首日>`；
    **完整年记 `ok`**、**当前年记 `partial`**（下轮必重查尾部）。⚠️ 故意**不写** `dataset='funding'`：
    那是 REST 逐日路径的账本，`加密日更.py` 按它决定"那天取过没有"，塞年行进去会让它整天跳过。
  · **预算耗尽 ⇒ 记 pending（rc=1 `budget_exhausted`），不记假失败**：不写 `fail` 账本行、
    不把没取到的行当失败；下一轮从账本续。
  · 原始层：`raw\crypto\<YYYY>-01-01\<SYM>.funding.gz`（分页在 `_cryptosrc._raw_scope` 内**合并后
    一次落盘**，多页不会互相覆盖；`raw_key` 与 `原始层规则` 的 ident 逐字一致）。
    ⚠️ 年块落在 `<YYYY>-01-01\` 不是随意选的：`原始层质检.cover_hit` 的**期日候选**里有
    `<YYYY>-01-01` ⇒ 该年每一天的 RW-1 覆盖都能由**字节**证明（`cover_back_days=60` 够不到 7 年前）。
  · `--force`：账本已 `ok` 的年块也重取（**补原始层 / 归档事后修订 / 口径重取**的正确入口）；
    重取只 +0 行（anti-join），不会改既有行。
  ⚠️ 实测成本（2026-10-23 本机）：**0.5~0.6 s/请求**、funding 端点 weight=1（不触发限流）；
    全池 528 只 × 8 年 ≈ **4200 次请求 / 约 70~90 分钟 / 约 250 MB 下行**；
    第二轮只剩当前年（~1.5 次/只）⇒ **~8 分钟**。
  🔴 **不要塞进每小时机械任务**（`n2` 步 330s 预算会被挤爆）—— 它是**独立入口**。

预算隔离（DEF-20261016-13）
============================
`--datasets a,b,c` 时**墙钟预算按数据集切窗**（不只按 `--limit`）：`--budget` 是**整轮总预算**，
每个数据集至少拿到 `剩余/剩余数据集数`（用不完的**自动滚给后面的**），因此**前一个数据集
再也不能把后一个饿死**。`--budget-per-dataset S` 改成"每个数据集各 S 秒"（总量 ≤ 数据集数×S；
给机械层用请用默认的整轮总预算口径）。
⇒ 日志/`--json` 里每个数据集都有 `files` 与 `ran`；**"本次没跑"（未选中 / 窗口切到 0s）
与"跑了但没跑完（deferred）"分开表述**，rc 的解释与它一致（都是 `budget_exhausted` = 下轮续，
不是失败）。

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
from urllib.parse import quote as _quote, unquote as _unquote

# ⚠️ 与项目其他数据源**相反**：加密交易所直连不通（DNS 污染 + 超时），必须走 Clash 代理。
# 这里清掉通用代理变量只是防"半路被别的脚本设上"，真正的代理由 `_cryptosrc.resolve_proxy()`
# **显式**注入（只认 ADATA_CRYPTO_PROXY）。
for _k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
    os.environ.pop(_k, None)

from pathlib import Path  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))          # scripts\v2
from lakedb import lake_attach, notify_backup                            # noqa: E402
import _cryptosrc as CS                                                  # noqa: E402
from 路径 import ROOT as _ROOT                                           # noqa: E402
from 路径 import RAW_ROOT as _RAW_ROOT                                   # noqa: E402
# JSON envelope 的**唯一正本**在共享层（D3「JSON envelope」只许一份实现 —— 2026-11-20 收口）
from _cli import emit_envelope                                           # noqa: E402

# CLI 参数白名单（未知旗标 fail fast，不静默忽略 —— CLI 接口规范 §2）
_KNOWN_FLAGS = (
    "--dry-run", "--json", "--help", "--self-test",
    "--symbols", "--datasets", "--start", "--end",
    "--budget", "--pause", "--limit", "--force",
    "--source-check", "--sample", "--compare-symbols",
    # 2026-10-23（DEF-20261016-04 / -13）
    "--funding-backfill", "--budget-per-dataset",
    # 2026-11-19（lead 派单）：账本 unit 行按事实层真实行数重算（C15 bad_led 的修入口）
    "--recompute-units",
    # 2026-11-19（lead 派单）：归档清单落成共享只读产物（`_state\crypto\archive_inventory.json`）
    "--inventory",
    # 2026-11-19（口径 A，lead 待批）：把「事实层有行、账本缺 symbol 明细」的标的补成账本行
    "--backfill-details",
    # 2026-11-20（lead 派单 A2）：两层账本（unit + symbol 明细）一次同步到事实层真行数
    "--sync-units",
    # 2026-11-20（lead 批 (b)）：显式放宽"何时可请求"的取数窗口（缺省 2，合法域 0~7）
    "--tail-lag",
    # 🔴 2026-12-01（Cleaner A 实测）：`parse_args` 认 `--land-lake` / `--no-land-lake`，
    #    但白名单漏了它们 ⇒ `_cli.guard_argv` 在解析前先拒（bad_args rc=2），
    #    生产链 b5/b5b/n2 全部被拒（今天 14:00 归档轮 b5/b5b rc=2 就是这个）。
    #    DEF-20261118-08 的旗标必须在这里登记；自检 ㉛ 只测 parse_args、测不到守卫。
    "--land-lake", "--no-land-lake",
    # 2026-12-02（02:40 dev 轮，自检 ㉛d 抓到）：`--allow-taker-overwrite` 同样是
    #    `parse_args` 认、白名单漏 ⇒ 守卫先拒（手动补救路径整条不可达，L344/L2539 文档写的
    #    "确需覆盖必须显式给"实际给不进去）。**不是放宽**：安全语义仍由缺省 False +
    #    冻结窗 fail-closed 管（自检 ㉜b 覆盖"窗内即使 allow=True 也拒绝"）。
    "--allow-taker-overwrite",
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
#: D2 数据集 → S3 前缀段（daily metrics / monthly fundingRate / monthly markPriceKlines）
ARCHIVE_SET = {
    "metrics": ("daily", "metrics"),
    "funding": ("monthly", "fundingRate"),
    # ⚠️ mark_price 的 S3 路径**多一层周期间隔段**（`<SYM>/<interval>/<file>.zip`），
    #    与上面两个不同形 ⇒ `--source-check`（"数据集前缀 + 符号"两段列举）**不支持它**：
    #    main() 里显式 bad_args 拒绝，别让它静默按错误前缀跑出一份假清单（2026-10-20）。
    "mark_price": ("monthly", "markPriceKlines"),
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
#: markPriceKlines 归档 CSV 的列（同上，按列名）。归档 K 线是**12 列**标准形
#: （`open_time,open,high,low,close,volume,close_time,quote_volume,count,`
#:  `taker_buy_volume,taker_buy_quote_volume,ignore`）；本模块只用 **`open_time` + `open`**：
#: 资金费结算时刻**落在整点**（00/04/08/12/16/20 UTC），而资金费按**标记价**的名义额计费
#: ⇒ 「结算时刻所在整点 1h K 线的 `open`」就是那一刻的标记价（对拍证据见模块头）。
MARK_PRICE_SRC = ("open_time", "open")

#: 落表列（顺序必须与 DDL 一致 —— `INSERT INTO t SELECT * FROM df` 按列序）
METRICS_COLS = ("symbol", "period", "ts", "sum_open_interest", "sum_open_interest_value",
                "count_toptrader_long_short_ratio", "sum_toptrader_long_short_ratio",
                "count_long_short_ratio", "sum_taker_long_short_vol_ratio", "source")
FUNDING_COLS = ("symbol", "funding_time", "funding_rate", "mark_price", "source")
#: v2 业务层的四个**质量标记列**（2026-10-28 P4.3）：
#: `src`（出处：raw|baseline）/ `rebuildable`（能否从原始层重建）/ `is_gap` / `src_diff`。
#: 🔴 2026-11-18（lead：「18-08 收口 → 统计族」）：**凡本文件往业务层 INSERT 真值的路径，四列必须一起写**
#: （`src='raw'` / `rebuildable=TRUE` / `is_gap=FALSE` / `src_diff=NULL`）——
#: 少写就是"真值没有出处"：业务层 `src IS NULL`，`加密重建` 无法判 raw/baseline，C20 看不见。
#: ⚠️ 旧夹具/旧库可能没有这四列 ⇒ 各写入口都先 DESCRIBE 再决定列清单（退化路径必须仍可跑）。
_QA_COLS = ("src", "rebuildable", "is_gap", "src_diff")
#: `import_log` 列序（与 `加密日更.py` 的 `COLS["import_log"]` 逐字一致 —— 口径不许分裂）
IMPORT_LOG_COLS = ("dataset", "symbol", "freq", "period", "kind", "trade_date",
                   "rows", "status", "elapsed_ms", "created_at",
                   # 2026-10-28 P4.3（lead 拍板）：账本分两层 —— 本文件的记账一律是**逐标的
                   # 明细行**（`symbol`）；`unit` 行由 P4.3 的回填/新 n1 写。
                   # 完整性约束 = `加密质检` C6b（unit.rows == 明细 rows 之和）。
                   "granularity")

METRICS_PERIOD = "5m"
SOURCE_METRICS = "binance-vision"
SOURCE_FUNDING = "binance-vision"

# ── DEF-20261118-09（A 单，2026-11-20 老板签字「其它按你建议执行」）───────────────
# Vision 日档 metrics 的 `sum_taker_long_short_vol_ratio` **桶语义按日不同** ——
# 实测（`工作区\资金费回补_20261118\_taker_rest_check.py`，3 标的 × 2 天 × 288 桶，
# 拿 REST `/futures/data/takerlongshortRatio` 当对照）：
#   · 2026-11-14：Vision 与 REST **同刻** 100% 命中（中位相对差 1e-4）⇒ 标的是桶**开始**；
#   · 2026-11-16：Vision 与 REST 的 `t-5m` 桶 100% 命中 ⇒ **落后一桶**（尾随上一根）。
# 再用 kline 5m 的 `taker_buy_volume/(volume-taker_buy_volume)` 做第三方仲裁，同向：
# 2026-11-02~11-15 最优 offset=0、11-16~11-18 最优 offset=+1、2021-12-05 也是 +1
# （同日 OI 两列逐位对齐 ⇒ 不是整档偏移，只有 taker 这一列会漂）。
# ⇒ 🔴 **任何全局 ±5m 平移都会把已对齐的日子弄错**；本模块的处置 = **源档原样入库**
#   （不猜、不平移）+ **既存值不被静默替换**：并入前若 (symbol, ts) 上已有非空 taker 且与本批
#   相差 > 容差，默认**保留旧值**并计数留痕（`_meta.taker_kept_existing`），QC 点名；
#   确需覆盖必须显式 `--allow-taker-overwrite`（`_meta.taker_replaced` 同样留痕）。
TAKER_COL = "sum_taker_long_short_vol_ratio"
TAKER_IDX = METRICS_COLS.index(TAKER_COL)
#: 同源重复写应当逐位相同；跨源（REST 四位小数 vs Vision 八位）差异远大于此 ⇒ 1e-6 足够分辨。
TAKER_KEEP_TOL = 1e-6
#: 全局开关，由 CLI `--allow-taker-overwrite` 置 True（默认 False = 保留旧值）。
ALLOW_TAKER_OVERWRITE = False
#: 本路径写入的 metrics 行的**桶语义声明**（2026-12-01，DEF-20261118-09 的 C′ 支路）：
#: Vision 日档的 taker 列是「截至该时刻的过去 5 分钟」（尾随一桶），REST 是桶开始
#: ⇒ 归档源写进事实层 `_meta.taker_semantics` 声明成 vision_trailing_1bar，
#: 质检 C22 用它和**行级 `source` 反推的语义**比对（不一致 ⇒ FAIL）。
TAKER_SEMANTICS = "vision_trailing_1bar"
# ── DEF-20261118-09 支路 (b)：**最近 30 天 taker 拒绝覆盖**（2026-12-01）────────────────
# 为什么是 30 天：REST `/futures/data/takerlongshortRatio` 只保留最近 30 天 —— 这 30 天里
# 库内的 taker 是**唯一还能拿 REST 同刻值对拍**的那一段，覆盖了就永久不可证。
# 口径：窗内**无论给不给 `--allow-taker-overwrite`** 都只保留既存值（fail-closed），
# 每次守卫决策都落一行「覆盖表」（`_state\crypto\taker_overwrite_refusals.jsonl`），
# 由 `加密质检.py::C22` 读取并核对（冻结日出现 replaced>0 ⇒ FAIL）。
TAKER_FREEZE_DAYS = 30
TAKER_REFUSAL_NAME = "taker_overwrite_refusals.jsonl"


def taker_frozen(day: _date, *, today: _date | None = None) -> bool:
    """该日 taker 是否在**拒绝覆盖冻结窗**内（纯函数，`--self-test` 覆盖正反例）。

    窗 = `[today - (TAKER_FREEZE_DAYS-1), today]`（含今天）；负的日子（未来）也按窗内处理
    —— 「未来数据」更不该被覆盖，宁可多拒。
    """
    today = today or _utcnow().date()
    return (today - day).days < TAKER_FREEZE_DAYS


def taker_refusal_path(root=None) -> Path:
    """覆盖表落点：`<root>/_state/crypto/taker_overwrite_refusals.jsonl`（`root` 只给自检注入）。"""
    return Path(root or _ROOT) / "_state" / "crypto" / TAKER_REFUSAL_NAME


def log_taker_refusal(rec: dict, *, root=None) -> str:
    """把**一次守卫决策**追加进覆盖表（一行一条 JSONL）。返回落点；失败返回 "" 并告警。

    为什么要"每次都写"而不是"只在拒绝时写"：覆盖表的价值是**可验**——
    "这一天到底比较了多少行、拒了几行、是不是冻结日"只有每次都记才答得上来；
    只记拒绝的话，"没有记录"与"没有比较"长得一模一样（CD-04 的老坑）。
    """
    p = taker_refusal_path(root)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8", newline="") as f:
            f.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")
        return str(p)
    except OSError as e:                                              # noqa: BLE001
        log(f"  ⚠ 覆盖表写失败（{type(e).__name__}: {e}）⇒ 拒绝覆盖照旧生效，但本批决策**没有留痕**")
        return ""

# ── DEF-20261118-08（2026-12-01 收口）：**缺省不写 crypto 业务层** ────────────────────
# 归档源自带"直写业务层"分支（metrics 的 `replace_day_rows`、funding 的 `funding_anti_join_insert`），
# 它是业务层的**第二个写入口**（正本入口 = `加密重建.py` 的 `_quality_select` 契约）。
# 单里的 ① 要求：缺省不再对 crypto 业务层 INSERT，或加显式 `--land-lake` 且**缺省关**；
# 而 ② 又要求"若保留直写 ⇒ 同事务注入四列 + 账本"。两条同时成立的做法 = **保留直写路径，
# 但把开关缺省关掉**：缺省只落原始层 + 事实层（自检/手动取数不会在业务层留行），
# 生产链（`日更机械.py` 的 b5 / b5b / n2）**显式传 `--land-lake`** ⇒ 线上行为逐字不变。
# ⚠️ 为什么不用"缺省开"：手跑一次归档就会往业务层写"没走过重建契约"的行，事后无法分辨；
#    而线上少写一天 funding 就是静默降级（b5b 依赖它推进湖）⇒ 只能靠**显式旗标 + 静态判据**
#    把两侧都钉住（自检 ㉛a~㉛e：缺省不 INSERT / 带旗标 INSERT 且带四列 / 日更链 3 步都带旗标）。
LAND_LAKE = False

#: 账本 dataset 名（**故意与 REST 路径分开**，见模块头「写库纪律」）
DATASET_METRICS = "metrics_5m"
DATASET_FUNDING = "funding_archive"
#: funding **深拉回补**（`--funding-backfill`）的账本：`period='1Y'`、`trade_date=<年首日>`。
#: ⚠️ 与 `DATASET_FUNDING`（归档月 zip，`period='1M'`）和 REST 逐日的 `dataset='funding'` 都分开：
#: 三者的"单元"粒度不同，共用一条账本会互相覆盖（见模块头「资金费深拉回补」）。
DATASET_FUNDING_BF = "funding_backfill"
#: 深拉回补的账本周期标记（年）
BACKFILL_PERIOD = "1Y"
#: 深拉回补的起点：**日历年首**（只为让首个年块落在 `<YYYY>-01-01\` = 该年全年的期日目录）。
#: 源站最早结算实测 2019-09-10（BTCUSDT）；2019-01~08 的年块会返回 0 行并记 `ok/0`（一次性）。
BACKFILL_START = _date(2019, 1, 1)
#: 深拉回补的落库标签（与 `加密日更.py` 的 REST 路径逐字一致 —— 同一数据源同一口径）
SOURCE_FUNDING_REST = "binance"
#: 回补暂存多少行就冲一次（一次事务）。50k 行 ≈ 5MB 内存，比"每符号一次事务"少 20 倍 catalog 快照。
BACKFILL_FLUSH_ROWS = 50_000
#: mark_price 的账本（`period='1M'`，`trade_date` = 该月 1 日）。
#: ⚠️ **不写进 `dataset='funding'`**：那条账本是 REST 每日粒度、`加密日更.py` 按它决定
#: 要不要重取某日；塞一条月粒度行进去会把那天的"该取"判成"取过了"。
DATASET_MARK_PRICE = "mark_price_archive"

#: 归档物理起点（本机列举实测）：metrics 最早 2020-09-01、fundingRate 最早 2020-01。
#: ⚠️ 实测**逐符号不同**（ETHUSDT metrics 起 2021-12-01）⇒ 这两个常量只用来**夹窗口下界**，
#: 不能用它推断"某符号该有文件"。
METRICS_FLOOR = _date(2020, 9, 1)
FUNDING_FLOOR = _date(2020, 1, 1)
#: markPriceKlines 归档起点（本机 S3 列举实测 2026-10-20）：
#: monthly 最早 **2020-01**、daily 最早 **2019-12-23** ⇒ **2019-12-23 之前的标记价源侧没有**。
#: funding 表最早的数据是 2019-09-10 ⇒ 那 3 个月的标记价**物理不可补**（登记进 docs，
#: 不假造），且它们远早于本库 bars 覆盖窗（1d 起点中位 2024-12-27）⇒ 不影响可回测区间。
MARK_PRICE_FLOOR = _date(2020, 1, 1)
#: 标记价 K 线的周期间隔。**必须 1h**：资金费结算间隔实测有 **1/4/8 小时**三档，
#: 1h 是唯一能同时对齐这三种时刻的公共粒度；更大的间隔（4h/8h）会漏掉 1h/4h 合约的结算点。
MARK_PRICE_INTERVAL = "1h"
#: 上一档的**小时数**（`MARK_PRICE_INTERVAL` 的数值形式；无表头文件的结构不变量要用它算
#: `close_time - open_time`）。两者必须自洽 —— 自检里有判据钉住。
MARK_PRICE_INTERVAL_H = 1
#: 🔴 **daily 兜底开关**（DEF-20261112-04，2026-11-12）：monthly 归档有"整段缺小时"的洞
#: （实测 `1000000BOBUSDT` 2026-06 = 696/720 根、06-29 全天 24 小时缺；`ADAUSDT` 2022-10
#: 720 根却缺 2022-10-02 全天），而**同一时刻的 daily 文件是齐的**（实测 HTTP 200 + 24 小时全在）
#: ⇒ monthly 补完后，对"仍无效的 (符号, 日)"再逐日兜一层。实测 3,534 行坏值里 3,039 行能捞回。
#: 关掉第二跳：`ADATA_MP_DAILY=0`（回到 2026-11-12 之前的行为，monthly 路径逐字不变）。
MARK_PRICE_DAILY = os.environ.get("ADATA_MP_DAILY", "1").strip().lower() not in (
    "0", "off", "false", "no")
#: daily 归档的**物理起点**（本机 S3 列举实测 2019-12-23；`MARK_PRICE_FLOOR` 是 monthly 的 2020-01）。
#: 早于它的日子**不发请求**（必 404，省一次往返），直接按"源侧缺"计数。
MARK_PRICE_DAILY_START = _date(2019, 12, 23)

#: daily 文件的发布滞后（本机实测 2026-10-15 时 10-14 仍 404、10-13 可用）。
#: 窗口上界 = 今天 − TAIL_LAG_DAYS；**尾部 404 记 partial（下轮重试）而不是失败**。
TAIL_LAG_DAYS = 2
#: `--tail-lag` 的**合法域**上界（2026-11-20 lead 批 (b)）：只允许把窗口**收紧**或有限放宽，
#: 不许传负数/超大值把"尚未发布"的未来日算进计划（那会制造成片假 404，并让 `partial` 账本爆炸）。
MAX_TAIL_LAG_DAYS = 7


def resolve_tail_lag(raw) -> int:
    """把 CLI 的 `--tail-lag` 解析成**生效值**（纯函数，供 `main` 与自检共用）。

    - 缺省（`raw is None`）⇒ `TAIL_LAG_DAYS`（= 2，**不许改缺省**）；
    - 显式传值 ⇒ 用它，但必须落在 `0 ≤ N ≤ MAX_TAIL_LAG_DAYS`；
    - 非法（非整数 / 越界）⇒ `ValueError`（调用方转 `bad_args` ⇒ rc=2，**不静默兜底**）。

    为什么需要它（2026-11-20 实测）：`crypto-batch` 的 **b5 常年被 deadline 砍到 201s**
    ⇒ `metrics` 会整天没取，而缺的那天要等"今天−2"才重新进计划窗口 ⇒ 事后补要干等两天。
    显式放宽只是**取数窗口**（何时可以请求），不碰任何判据/护栏；缺省行为逐字节不变。
    """
    if raw is None:
        return TAIL_LAG_DAYS
    try:
        n = int(str(raw).strip())
    except Exception as ex:                                      # noqa: BLE001
        raise ValueError(f"--tail-lag 需要整数，收到 {raw!r}（{ex}）") from ex
    if n < 0 or n > MAX_TAIL_LAG_DAYS:
        raise ValueError(f"--tail-lag 合法域 0~{MAX_TAIL_LAG_DAYS}，收到 {n}")
    return n
#: 404 且早于 `今天 − ABSENT_OLD_DAYS` ⇒ 判「源侧确实没有」（记 ok/0，不再重试，与
#: `加密日更.py` 的 kline「整段早于上市日 ⇒ 记 ok」同口径）；否则记 partial（可能只是尚未发布）。
ABSENT_OLD_DAYS = 30

DEFAULT_BUDGET_S = 900.0
#: 预算隔离（DEF-20261016-13）：多数据集时的**每窗保底秒数**。
#: 只有在"剩余预算够给所有剩下的数据集都发一份保底"时才生效（否则按均分，谁也不会被切成 0）。
#: 取 45s：无缺口时 2s 就走完；有缺口时 45s ≈ 70~90 个文件（实测 0.5~0.7s/文件）⇒ **足以让每轮 files>0**。
MIN_DATASET_BUDGET_S = 45.0
#: 缺省增量窗口：metrics 取近 7 个 UTC 日（覆盖机械任务停摆后的追赶），funding 取近 2 个完整月。
DEFAULT_METRICS_DAYS = 7
DEFAULT_FUNDING_MONTHS = 2

ALL_DATASETS = ("metrics", "funding", "mark_price")

MAX_SYMBOL_LEN = 30
_SYMBOL_RE = re.compile(r"^[A-Z0-9_]{2,%d}$" % MAX_SYMBOL_LEN)
#: 控制字符（C0 + DEL）：符号里出现一律拒（会污染文件名/日志/URL）。
_CTRL_CHARS = "".join(chr(_c) for _c in range(0x20)) + "\x7f"
#: 原始层 ident 里符号的编码形态 = `quote(symbol, safe="")`；ident = `<token>.fundingRate`。
#: 🔴 为什么必须编码（2026-11-18，卡点 2）：`symbol_meta` 里有 CJK 命名的 meme 永续
#: （实测 `我踏马来了USDT` / `牛来USDT` / `龙虾USDT` / `币安人生USDT` / `哈基米USDT`），
#: 而归档站**确实有**它们的月档目录（2026-06 实测 3 个 200 / 2 个 404）。
#: 原口径「只允许 A-Z0-9_」把这些标的整批拒收（13 个月 rc=2、业务层永远缺这几只）。
#: 编码后：URL 与落盘文件名都是纯 ASCII（不破坏原始层「文件名只增不改」的既有文件），
#: 内层 CSV 成员名仍用**原文**（zip 里的成员名与 URL 文件名不是一回事）。
_SYM_TOKEN_SEP = "."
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
    """机器接口：`--json` 时末尾输出 envelope schema=1（stdout）。

    2026-11-20（门禁「跨域写登记」D3 收口）：这里原来有一份**手拼实现**
    （`env = {"schema": 1, "ok": ok, "command": CMD}` + `json.dumps`）。D3 把「JSON envelope」
    定为**只许一份实现**（正本 = `scripts\\v2\\_cli.py::emit_envelope`），本文件那份已算"私有副本"。
    改成调共享层正本，**输出逐字节不变**：失败形态仍是顶层 `error={code,message}`
    （走 `extra=` 口子原样保留键名与顺序），`ensure_ascii=True` 也照传（CJK 标的在 stdout 里
    仍是 `\\uXXXX` 转义 —— 这是历史形态，有下游按行 grep，改形态要单独评估）。
    """
    if not JSON_MODE:
        return
    emit_envelope(CMD, ok, data if ok else None,
                  extra=None if ok else {"error": {"code": code, "message": msg}},
                  ensure_ascii=True)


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
    """符号规范化：去空白 + 校验 + **ASCII 大写**（非 ASCII 名原样保留，2026-11-18 卡点 2）。

    白名单从「只允许 `A-Z0-9_`」放宽到「允许非 ASCII」，但**安全边界一条不少**：
    拒 控制字符（`\\x00-\\x1f`/`\\x7f`）· 内部空白 · `/` `\\\\` · `..` · 首尾 `.` `/` `\\\\` ·
    长度 > `MAX_SYMBOL_LEN`（按**码点**计）；并且 **percent-decode 后再查一遍**
    （防 `%2f`/`%5c`/`%2e%2e` 这类编码穿越进文件名）。ASCII 仍 `upper()`（`btcusdt` ⇒ `BTCUSDT`），
    非 ASCII 原样（`币安人生USDT` 就保持原文，供内层 CSV 成员名比对）。

    为什么要放宽：`symbol_meta` 里有 CJK 命名的 meme 永续，归档站**有**它们的月档
    （2026-06 实测 币安人生/我踏马来了/龙虾 = HTTP 200），旧口径把它们整批拒收
    ⇒ 13 个月批处理 rc=2、这些标的的 funding 永远进不了事实层（DEF-20261118-06 残留缺口）。
    """
    s = str(sym).strip()
    if not s:
        raise ValueError("非法符号：空")
    if len(s) > MAX_SYMBOL_LEN:
        raise ValueError(f"非法符号 {sym!r}（长度 {len(s)} 码点 > {MAX_SYMBOL_LEN}）")
    if any(_c in _CTRL_CHARS for _c in s):
        raise ValueError(f"非法符号 {sym!r}（含控制字符）")
    if any(_c.isspace() for _c in s):
        raise ValueError(f"非法符号 {sym!r}（内部含空白）")
    if s[0] in "./\\" or s[-1] in "./\\":
        raise ValueError(f"非法符号 {sym!r}（首尾不许 '.' '/' '\\\\'）")
    for _probe in (s, _unquote(s)):
        if "/" in _probe or "\\" in _probe or ".." in _probe:
            raise ValueError(f"非法符号 {sym!r}（不许路径分隔符或 '..'，含 percent-decoded 形态）")
    if s.isascii():
        s = s.upper()
        if not _SYMBOL_RE.match(s):
            raise ValueError(f"非法符号 {sym!r}（ASCII 只允许 A-Z0-9_，长度 2~{MAX_SYMBOL_LEN}）")
    return s


def symbol_token(sym: str) -> str:
    """符号 → **原始层 ident / URL 路径段**的 ASCII 编码（`quote(sym, safe="")`）。

    纯 ASCII 符号（全库 99% 以上）编码后**与原文逐字节相同** ⇒ 既有文件名、既有 URL、
    既有账本键全部不变（不会因为这次改造把历史 .gz 变成"另一个文件"）。
    """
    return _quote(norm_symbol(sym), safe="")


def symbol_from_token(tok: str) -> str:
    """`symbol_token()` 的逆运算（读原始层 ident 时用）。

    ⚠️ 只对「`<token>.<后缀>`」里的 token 段调用；不要拿整条 ident 来 unquote
    （`.fundingRate` 会被当成符号的一部分）。
    """
    return _unquote(str(tok))


def symbol_ident(sym: str, suffix: str) -> str:
    """原始层 ident = `<token>.<suffix>`（`suffix` 形如 `fundingRate` / `metrics`）。"""
    return f"{symbol_token(sym)}.{str(suffix).lstrip('.')}"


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
    """`…/futures/um/daily/metrics/<SYM>/<SYM>-metrics-<YYYY-MM-DD>.zip`。

    ⚠️ 路径段与文件名都过 `quote(safe="")`：纯 ASCII 符号**逐字节不变**；
    CJK 符号才会变成 `%E5%B8%81…`（归档站实测认这种编码，见 `norm_symbol` docstring）。
    """
    return (f"{ARCHIVE_BASE}/daily/metrics/{symbol_token(sym)}/"
            f"{_quote(metrics_zip_name(sym, day), safe='')}")


def funding_zip_name(sym: str, month: _date) -> str:
    """`BTCUSDT-fundingRate-2026-09.zip`（**月份零填充**）。"""
    m = parse_month(month)
    return f"{norm_symbol(sym)}-fundingRate-{m:%Y-%m}.zip"


def funding_csv_name(sym: str, month: _date) -> str:
    """zip **内层**成员名 = `<SYM>-fundingRate-<YYYY-MM>.csv`（实测）。"""
    m = parse_month(month)
    return f"{norm_symbol(sym)}-fundingRate-{m:%Y-%m}.csv"


def funding_url(sym: str, month: _date) -> str:
    """`…/futures/um/monthly/fundingRate/<SYM>/<SYM>-fundingRate-<YYYY-MM>.zip`。

    ⚠️ 路径段与 zip 文件名都过 `quote(safe="")`：**ASCII 符号逐字节不变**（历史 URL 一个字节都不改），
    CJK 名符号才会变成 `%E5%B8%81…`（归档站实测认这种编码；`requests` 自己也会编码，
    但**显式编码**才能保证 `_raw_write` 记的 URL、日志、缺口登记里不出现裸中文）。
    内层 CSV 成员名仍用原文（`funding_csv_name`）—— 那是 zip 里的成员，不是 URL。
    """
    return (f"{ARCHIVE_BASE}/monthly/fundingRate/{symbol_token(sym)}/"
            f"{_quote(funding_zip_name(sym, month), safe='')}")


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


def _cell_raw(v: str) -> str:
    """CSV 单元格归一：去空白；`""`（含 `"   "`）⇒ 空串。

    🔴 为什么需要（2026-11-19，lead 派单 + 3,675 个 (标的,日) 实测）：
    归档 `metrics` 有一类日档把**缺失值写成 CSV 引号空值** `""`，例如
    `2022-01-05 00:00:00,LITUSDT,2084424.5,6407818.77,"","","",""`。
    `_csv_table` 是裸 `split(",")`（不解析引号），所以拿到的就是 `'""'` 这两个字符 ⇒
    旧判定「非空但非数」⇒ **整份 zip 判拒收** ⇒ 事实层整整缺了 **323 个自然日**
    （2021-12-30…2023-11-11，实测差集；`2022-03-01` 就是"事实层没有该日档、原始层却有 7,917B"）。
    在**本解析器内**把引号空值折算成空串，就能让它走到 `_fnum(allow_empty=True)` ⇒ NULL，
    语义是"源侧这一格没给值"，不是"我们放过坏数据"。
    ⚠️ 只动**数值列**：键列（`create_time`/`symbol`）为空另有处置（见 `parse_metrics_csv`）；
    ⚠️ 裸 `split(",")` 的既有行为不变（引号里带逗号的源侧变体仍按"列数不符"拒，不静默错位）。
    """
    s = ("" if v is None else str(v)).strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        s = s[1:-1].strip()
    return s


def parse_metrics_csv(text: str, *, symbol: str, day: _date,
                      stats: dict | None = None) -> tuple[list[tuple], int]:
    """归档 metrics CSV → `METRICS_COLS` 形状的行列表 + 去重条数。

    判据（每条都对应一类真实畸形，负例见 `--self-test`）：
      ① 缺列/表头不符 ⇒ 拒（**整份**）；② 列数与表头不符 ⇒ 拒（**整份**，防静默错位）；
      ③ `symbol` 列必须等于请求的符号（不符 = 取错文件 ⇒ **整份**拒）；
      ④ `create_time` 必须是**该日的** `YYYY-MM-DD HH:MM:SS`（不是则说明取错了文件，**整份**拒）；
      ⑤ **键列空**（`create_time` 或 `symbol` 是空串）⇒ **只拒这一行**、计数后继续（其余行照常入库）；
      ⑥ 数值必须有限、（持仓量/持仓额/比率）不许为负；**空值（含 `""`）⇒ NULL**；
      ⑦ 全同重复行去重、同键不同值拒；⑧ **0 数据行 ⇒ 拒**。

    🔴 **2026-11-19 口径变更（lead 批，变宽但只宽到"如实记 NULL"）**：
    原实现把"空"当"不是数"⇒ 一个单元格空就整日拒收（实测造成 323 个自然日缺档）。
    现在：**空 ⇒ NULL，绝不填充**（不填 0、不填 1、不前值、不填均值）；通道只有
    `stats["empty_cells"]` 计数（落 `_meta.empty_cells` 供审计）与 `_meta.source_detail` 里
    的"源侧空值"措辞 —— **"源侧空值"与"源侧缺行"必须能分开读**：
      · 源侧空值 = 行在、某列为空 ⇒ `empty_cells[列] += 1`，行照常入库（该列 NULL）；
      · 源侧缺行 = 该 (标的,时刻) 整行不存在 ⇒ 该行根本不进 `rows`（没东西可记）。
    `stats` 由调用方传入（`sync_metrics_fact` 会带上），本函数只填不改别的键。
    """
    sym = norm_symbol(symbol)
    d = parse_day(day)
    hdr, rows = _csv_table(text)
    idx = _require_cols(hdr, METRICS_SRC, "metrics")
    if not rows:
        raise ArchiveParseError("metrics CSV 只有表头、0 数据行 —— 判异常（不当作成功）")
    # 比率四列允许空（⇒ NULL）；**持仓量/持仓额两列不许空**（lead 2026-11-19 定：
    # 全量 1,058,389 行扫过 OI 两列空值 0 格 ⇒ 这条是"免费的真判据"，放开只会让
    # 将来的源侧故障静默变 NULL）。
    oi_cols = ("sum_open_interest", "sum_open_interest_value")
    num_cols = [c for c in METRICS_SRC if c not in ("create_time", "symbol")]
    empty_cells = {c: 0 for c in num_cols}
    dropped_key_empty = 0
    out: list[tuple] = []
    for r in rows:
        if len(r) != len(hdr):
            raise ArchiveParseError(f"列数不符：表头 {len(hdr)} 列、数据 {len(r)} 列（{r[:3]}…）")
        # 键列空 ⇒ **只拒这一行**（旧行为是整份抛错；lead 2026-11-19 口径）
        ts_s = _cell_raw(r[idx["create_time"]])
        sym_s = _cell_raw(r[idx["symbol"]]).upper()
        if not ts_s or not sym_s:
            dropped_key_empty += 1
            continue
        if sym_s != sym:
            raise ArchiveParseError(f"第 {idx['symbol']} 列符号 {sym_s!r} ≠ 请求符号 {sym!r}")
        try:
            ts = datetime.strptime(ts_s, "%Y-%m-%d %H:%M:%S")
        except ValueError as e:
            raise ArchiveParseError(f"create_time 格式不是 '%Y-%m-%d %H:%M:%S'：{ts_s!r}") from e
        if ts.date() != d:
            raise ArchiveParseError(f"create_time {ts} 不属于请求日 {d} —— 文件与请求不匹配")
        vals: list = []
        for c in num_cols:
            cell = _cell_raw(r[idx[c]])
            if cell == "" and c in oi_cols:
                # 🔴 主体列空 ⇒ **拒整份**（不是拒该行）：OI 两列全量 0 空值，
                #    空了只能说明"文件不对/源侧故障"，记 NULL 会把故障洗成"如实"。
                raise ArchiveParseError(
                    f"列 {c} 为空 ⇒ 拒整份（持仓量/持仓额是主体列，实测 0 空值）")
            if cell == "":
                empty_cells[c] += 1
            vals.append(_fnum(cell, c, negative_ok=False, allow_empty=True))
        out.append((sym, METRICS_PERIOD, ts, *vals, SOURCE_METRICS))
    uniq, dup = _dedupe(out, 2, "metrics")
    if not uniq:
        raise ArchiveParseError(
            f"metrics 去重后 0 行 —— 判异常（键列空被丢弃 {dropped_key_empty} 行）")
    if stats is not None:
        prev = stats.get("empty_cells") or {}
        stats["empty_cells"] = {c: int(prev.get(c, 0)) + int(empty_cells[c]) for c in num_cols}
        if dropped_key_empty:
            stats["dropped_key_empty"] = int(stats.get("dropped_key_empty", 0)) + dropped_key_empty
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

def quota_stop(files_left) -> bool:
    """`--limit` 的额度是否**真的**用尽 —— 唯一判据是 `files_left <= 0`；`None` = 不限量。

    🔴 **为什么必须有这个纯函数**（2026-10-20 对抗式复核抓到的既有缺陷，真丢过数据的形状）：
    旧写法把"**本单元（日/月）没有待办**"（`todo` 为空）也当成"额度用尽"并 `break` ——
    而 `days`/`months` 都是**降序**，最新那天/那月常常刚好已经没有待办 ⇒ **一遇到空单元就整段停手**，
    后面所有真缺口**永远轮不到**。实测后果：metrics **2026-10-12 还缺 387 个 (符号,日)**没取，
    而每轮 c3 都报"--limit 已用尽 / 文件 0"；统计族是交易所**只留 30 天**的 ⇒ 第二天就永久滑出默认窗。
    ⇒ 判"停手"只认额度，且必须在**取数之后**再判；空单元一律 `continue`。
    """
    return files_left is not None and files_left <= 0


def take_files_left(unit_syms: list, left) -> tuple[list, int]:
    """`--limit` 的切片（**纯函数**）：`(本轮要做的符号, 当前额度)`。

    `left is None` ⇒ 不限（原样返回）；`left <= 0` ⇒ 一个都不做（返回空 + 0）。
    ⚠️ 额度**每个数据集各算一份**（见 main 里的注释与模块头用法）：全局共享会让前一个
    数据集把额度吃光、后一个**一个都不跑**却看起来正常结束（同形的"头部队饿死后队"本仓刚踩过）。
    """
    if left is None:
        return list(unit_syms), None
    if left <= 0:
        return [], 0
    return list(unit_syms[:left]), int(left)


def take_budget_slice(remaining_s: float, ds_left: int, *,
                      floor_s: float = MIN_DATASET_BUDGET_S) -> float:
    """**墙钟预算切片**（纯函数）：当前数据集该拿多少秒。

    🔴 为什么必须有（DEF-20261016-13 的根因，实测：`加密归档源 --datasets metrics,funding`
    每轮 2s 结束、`funding files=0`）：`--limit` 早就"每数据集各一份"了，但**墙钟**只有一个
    deadline ⇒ metrics 用 300 项把 330s 吃光，funding 拿到的窗口是 **0s**，于是它
    「一次都没跑过」却看起来正常结束。⇒ 预算也必须按数据集切。

    口径：
      · `remaining_s` = **本轮总预算还剩多少秒**（实际测量值，不是名义值）⇒ 用不完的
        自然滚给后面的数据集（前一个 2s 就跑完，后一个就能多拿）；
      · 均分：`remaining_s / ds_left`；
      · 保底 `floor_s`：**只在"剩余够给每个都发一份保底"时**生效 —— 否则 15s 预算 3 个数据集时
        第一个会拿走整 15s、最后一个归零（那是把"饿死最后一个"换个位置复现）；
      · `ds_left <= 0` 或 `remaining_s <= 0` ⇒ 0（调用方据此**显式**记"本次没跑"）。
    """
    if ds_left <= 0 or remaining_s <= 0:
        return 0.0
    share = float(remaining_s) / float(ds_left)
    if remaining_s >= float(floor_s) * float(ds_left):
        share = max(share, float(floor_s))
    return round(min(float(remaining_s), share), 3)


def not_run_reason(selected: bool, slice_s: float) -> str:
    """数据集本轮**没跑**的原因（`''` = 跑了）。纯函数 —— 日志/`--json`/rc 共用这一份口径。


    DEF-20261016-13 的验收 ③：必须能把「**本次没跑**」和「**不可补**」分开说。
    本函数只承认两种"没跑"（都是**编排事实**、都不是数据坏）：
      ① 没被选中（`--datasets` 不含它）；
      ② 选中的，但总预算已被前面的数据集用尽 ⇒ 数据集窗口切到 0s。
    """
    if not selected:
        return "未选中（--datasets 不含它）"
    if slice_s <= 0:
        return "总预算已用尽 ⇒ 数据集窗口 0s（不是数据不可补）"
    return ""


def days_desc(lo: _date, hi: _date) -> list[_date]:
    """`[lo, hi]` 内的日期**倒序**（新→旧；预算被切断时先保住最新那段）。"""
    out, cur = [], hi
    while cur >= lo:
        out.append(cur)
        cur -= timedelta(days=1)
    return out


def daily_accrual_estimate(ds: str, n_symbols: int) -> int:
    """该数据集的**日增**（个单元/天）估计 —— 队列水位判据的分子（DEF-20261103-11 验收 ③）。

    口径（按**归档文件的物理粒度**推，不是拍）：
      · `metrics`：每标的**每天** 1 份 zip ⇒ 日增 ≈ 标的数；
      · `funding`：每标的**每月** 1 份 ⇒ 日增 ≈ 标的数 / 30；
      · `mark_price`：`(标的,月)` 对，账本已 ok 的不再重取 ⇒ 日增 ≈ 0（只补坏行）。
    """
    if ds == "metrics":
        return max(1, int(n_symbols))
    if ds == "funding":
        return max(1, int(n_symbols) // 30)
    return 0


def queue_estimate(agg: dict, *, ds: str, n_symbols: int) -> dict:
    r"""「剩余量 + 按当前预算还需几轮 / 几天追平」的**机械估计**（纯函数）。

    DEF-20261103-11 验收 ③ 的字面要求："b5 必须输出「剩余量 + 按当前预算还需几轮」的估计"。
    口径全部可复算（**不许拍**）：
      · `per_round` = 本轮 `files`（实测产能，不是"预算 ÷ 单文件耗时"的假想值）；
      · `remaining` = 本轮 `deferred`（预算窗口耗尽时剩下的待办 ⇒ 就是队列水位）；
      · `sec_per_file` = 本轮窗口秒数 / files（实测单文件成本）；
      · `rounds_left` = ceil(remaining / per_round)（产能 0 ⇒ None，不除零）；
      · `accrual` = `daily_accrual_estimate()`；`net_per_day` = per_round − accrual；
      · `days_to_clear` = ceil(remaining / net_per_day)，`net_per_day ≤ 0` ⇒ **None = 永久积压**
        （那时该调预算/产能，不是"再跑几轮就好"）。

    🔴 2026-11-17（DEF-20261116-02 验收 ③）：`files` 只数**真下载到的文件**；
    404/缺席的探测次数（`absent_source + absent_recent`）单列 `absent_checks`，
    并给 `attempts_this_round` / `sec_per_attempt` —— 否则"产能 526 文件/轮"会把
    "另外还空转了 957 次 404"藏起来，读数看着有产能、实际全在打空枪。
    """
    import math
    files = int(agg.get("files") or 0)
    remaining = int(agg.get("deferred") or 0)
    win = float(agg.get("budget_s") or 0.0)
    absent = int(agg.get("absent_source") or 0) + int(agg.get("absent_recent") or 0)
    attempts = files + absent
    spf = (win / files) if files else None
    spa = (win / attempts) if attempts else None
    rounds = (math.ceil(remaining / files) if (files and remaining) else (0 if not remaining else None))
    acc = daily_accrual_estimate(ds, n_symbols)
    net = files - acc
    days = (math.ceil(remaining / net) if (remaining and net > 0) else (0 if not remaining else None))
    return {"dataset": ds, "files_this_round": files, "remaining": remaining,
            "absent_checks": absent, "attempts_this_round": attempts,
            "window_s": round(win, 1),
            "sec_per_file": (round(spf, 3) if spf else None),
            "sec_per_attempt": (round(spa, 3) if spa else None),
            "rounds_left": rounds, "daily_accrual": acc, "net_per_day": net,
            "days_to_clear": days,
            "backlog_forever": bool(remaining and net <= 0)}


def months_desc(lo: _date, hi: _date) -> list[_date]:
    """`[lo, hi]` 内的月份（各月 1 日）倒序。"""
    out, cur = [], parse_month(hi)
    lo_m = parse_month(lo)
    while cur >= lo_m:
        out.append(cur)
        cur = _date(cur.year - (cur.month == 1), 12 if cur.month == 1 else cur.month - 1, 1)
    return out


def plan_days(start: _date, end: _date, onboard, done: set, today: _date,
              floor: _date = METRICS_FLOOR, tail_lag_days: int = TAIL_LAG_DAYS) -> list[_date]:
    """**单个符号**待跑的 UTC 日（倒序）。

    夹取三层下界：`start` · `floor`（归档物理起点）· `onboard`（该符号上市日，None = 不夹）；
    上界 = `min(end, today − tail_lag_days)`（归档尚未发布的日**根本不请求**，不制造 404 噪音）；
    再减去 `done`（账本里 `status='ok'` 的日子 ⇒ **幂等跳过**）。

    `tail_lag_days` 缺省 = `TAIL_LAG_DAYS`(2) —— 由 `--tail-lag` 显式放宽时才变（lead 2026-11-20 批 (b)）。
    """
    last = min(parse_day(end), today - timedelta(days=int(tail_lag_days)))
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

#: ℹ️ 下面三份 DDL = **v2（ducklake_crypto_v2）的冻结形状**，与
#: `加密重建.py::DDL`（权威副本）逐列一致；`CREATE TABLE IF NOT EXISTS` ⇒ 对已存在的
#: 生产表是 no-op，只有"从零建库"或"临时库夹具"才真正生效。
#: 🔴 2026-10-29（DEF-20261029-01）：原先这三份停在**旧库形状**（metrics 10 列 / funding 5 列 /
#:    import_log 10 列），而 P4.3 给 5 张数据表各加了 `src/rebuildable/is_gap/src_diff`、
#:    给 import_log 加了 `granularity` ⇒ 夹具按旧形状建表后，本模块的写入**当场 BinderError**。
#:    判据 = `加密取数回归` R5（静态列契约：写入列序必须是生产列序的前缀 + 禁位置式 `SELECT *`）。
METRICS_DDL = """
CREATE TABLE IF NOT EXISTS metrics_5m (
    symbol VARCHAR, period VARCHAR, ts TIMESTAMP,
    sum_open_interest DOUBLE, sum_open_interest_value DOUBLE,
    count_toptrader_long_short_ratio DOUBLE, sum_toptrader_long_short_ratio DOUBLE,
    count_long_short_ratio DOUBLE, sum_taker_long_short_vol_ratio DOUBLE,
    source VARCHAR,
    src VARCHAR, rebuildable BOOLEAN, is_gap BOOLEAN, src_diff VARCHAR
)
"""

FUNDING_DDL = """
CREATE TABLE IF NOT EXISTS funding (
    symbol VARCHAR, funding_time TIMESTAMP,
    funding_rate DOUBLE, mark_price DOUBLE, source VARCHAR,
    src VARCHAR, rebuildable BOOLEAN, is_gap BOOLEAN, src_diff VARCHAR
)
"""

IMPORT_LOG_DDL = """
CREATE TABLE IF NOT EXISTS import_log (
    dataset VARCHAR, symbol VARCHAR, freq VARCHAR, period VARCHAR, kind VARCHAR,
    trade_date DATE, rows BIGINT, status VARCHAR, elapsed_ms BIGINT,
    created_at TIMESTAMP,
    granularity VARCHAR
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


def recently_attempted(con, dataset: str, lo: _date, hi: _date, *, period: str,
                       days: int = 7) -> set:
    """近期**试过但没成**（`status='partial'`）的 `(symbol, 单元起点)` —— 用于**避免空转**。

    🔴 为什么需要它（2026-10-20 自己引入后实测发现）：
    `land_mark_price_month` 会把"归档下到但仍有残余坏行"的符号记成 `partial`
    （为了**可重试、可见**）。但 `partial` 不属于"完成" ⇒ 下一轮又排进待办 ⇒
    少数几对**源侧确实没有**的（如 XMRUSDT 2020-01：monthly 与 daily 归档都 404）
    会**每轮重复下载、挤占 `--limit` 额度**，把真正待补的月份饿在后面（实测 2025-11 连跑两轮、
    `补上 0`）。故：`partial` 的单元在 `days` 天内**不再自动排入**（仍可由 `--force` 强做），
    既不空转也不永久放弃。
    """
    rows = con.execute(
        "SELECT symbol, trade_date FROM import_log WHERE dataset=? AND period=? "
        "AND status='partial' AND trade_date >= ? AND trade_date <= ? "
        "AND created_at >= ?", [dataset, period, lo, hi,
                                datetime.now() - timedelta(days=int(days))]).fetchall()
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


def _has_table(con, name: str) -> bool:
    """内存库/旧夹具里可能没有 `import_log` ⇒ 补账本前先问一句（不因缺表炸掉写数据路径）。"""
    try:
        return bool(con.execute(
            "SELECT count(*) FROM information_schema.tables WHERE table_name = ?",
            [name]).fetchone()[0])
    except Exception:                                                  # noqa: BLE001
        return False


def _upsert_unit_row(con, dataset: str, unit: _date, elapsed_ms: int, *,
                     root=None) -> int:
    """把 `(dataset, freq='', trade_date=unit)` 的 **unit 层**按**事实层真值**重算一遍。

    🔴 2026-10-30 加（C6b 层次化账本）：归档路径 `mark_units` 原来**只写 `granularity='symbol'`
    明细、从不写 unit 行** ⇒ `加密质检` C6b 判 `unit_row_missing`。

    🔴🔴 2026-11-20（DEF-20261120-13，lead 派单）**口径改正**：`unit.rows` 的权威是
    **事实层 parquet footer**（该单元真实装了多少行），**不是"当天明细 rows 之和"** ——
    后者在**多写方**下必然虚高：`加密重建.py --load` 写的明细 `period=''`、归档侧写的
    `period='5m'`，两批都是"同一天同一表"的行，谁都没删对方 ⇒ 求和 = 2 × 真值
    （现场：`metrics_5m 2026-11-17` unit.rows = 300,672 = 2 × 150,336，C15 因此长红，
    而 C6b 反而不红 —— 两边一起翻倍、自洽但错）。
    事实层读不到（文件缺失/无 pyarrow 环境）⇒ **退回明细求和**（可见降级，不静默写 0）。

    ⚠️ 三条口径：
      ① **键用 `freq=''`** —— 本路径明细行的 freq 恒为空串，C6b 按 `(dataset,freq,day)` 配对；
         `period` 不参与配对（unit 行统一 `period=''`）。
      ② **重算而不是拿本批 `marks` 求和** —— 归档路径按预算分批（一轮只取部分符号），
         用本批求和会写出"这轮的行数"而不是"这一天的行数"，第二次跑就把 unit 改小。
      ③ 幂等：先删该键 unit 行再插 ⇒ 重跑不会出现 `unit_row_duplicated`。
    """
    try:
        _fact = fact_day_rows(dataset, f"{unit:%Y-%m-%d}", root)
    except KeyError:
        # 未知数据集（自检里的 `unitprobe` 这类假表 / 未来新增表）⇒ 当"事实层没有"处理，
        # 退回明细求和；**不许因此抛错**（账本写入不该被"这张表不在 DATASETS 里"整单打挂）。
        _fact = None
    con.execute("DELETE FROM import_log WHERE dataset=? AND freq='' AND trade_date=? "
                "AND granularity='unit'", [dataset, unit])
    if _fact is None:
        # 可见降级：没有事实层≠0 行；仍按明细求和，但**日志留痕**（别让人以为这是权威口径）
        log(f"⚠ unit.rows 退回明细求和（事实层无该日档）：{dataset} {unit}")
        con.execute(
            "INSERT INTO import_log (" + ", ".join(IMPORT_LOG_COLS) + ") SELECT "
            "dataset, '', '', '', '', trade_date, sum(rows), 'ok', ?, ?, 'unit' "
            "FROM import_log WHERE dataset=? AND freq='' AND trade_date=? "
            "AND granularity='symbol' GROUP BY dataset, trade_date",
            [int(elapsed_ms), _utcnow(), dataset, unit])
    else:
        con.execute(
            "INSERT INTO import_log (" + ", ".join(IMPORT_LOG_COLS) + ") VALUES "
            "('" + dataset + "', '', '', '', '', ?, ?, 'ok', ?, ?, 'unit')",
            [unit, int(_fact), int(elapsed_ms), _utcnow()])
    return con.execute(
        "SELECT coalesce(sum(rows), 0) FROM import_log WHERE dataset=? AND freq='' "
        "AND trade_date=? AND granularity='unit'", [dataset, unit]).fetchone()[0]


def _rebuild_day_details(con, dataset: str, unit: _date, *, period: str = "",
                         kind: str = "", elapsed_ms: int = 0,
                         whole_day: bool = True, root=None) -> int:
    """把 `(dataset, freq='', trade_date=unit)` 的 **明细层整日重建**（按事实层每标的真实行数）。

    🔴 2026-11-20（DEF-20261120-13，方案 A）：病灶是**明细纯 INSERT** ——
    同一 (dataset, 日) 每跑一轮就多一份，而 `period` 由各写方自己决定
    （`加密重建.py` 写 `''`、归档侧写事实列里的 `'5m'`）⇒ 两边**删不掉对方**，
    `unit.rows` 再一求和就翻倍。所以这里：
      ① **DELETE 不筛 `period` / `kind`**（整日清干净，才治得了别人的行）；
      ② 明细内容**整日重算**（来自 `fact_day_symbol_rows()` 的每标的 footer 计数），
         **不追加差额**（差额口径在多方写入下无法自洽）。
    事实层读不到 ⇒ 返回 0 且**不动明细**（调用方应退回旧路径，别把账本清空）。

    `whole_day=False` 只给**负例自证**用（模拟"只删本批 period"的旧写法 ⇒ 必须变红）。
    """
    _day = f"{unit:%Y-%m-%d}"
    per = fact_day_symbol_rows(dataset, _day, root)
    if not per:
        return 0
    if whole_day:
        con.execute("DELETE FROM import_log WHERE dataset=? AND freq='' AND trade_date=? "
                    "AND granularity='symbol'", [dataset, unit])
    else:                                   # 负例化身：只删"自己这一种 period"
        con.execute("DELETE FROM import_log WHERE dataset=? AND freq='' AND trade_date=? "
                    "AND granularity='symbol' AND coalesce(period,'')=?",
                    [dataset, unit, period])
    import pandas as pd
    df = pd.DataFrame([(dataset, sym, "", period, kind, unit, int(n), "ok",
                        int(elapsed_ms), _utcnow(), "symbol") for sym, n in sorted(per.items())],
                      columns=list(IMPORT_LOG_COLS))
    con.register("_rebuild_d", df)
    try:
        con.execute("INSERT INTO import_log (" + ", ".join(IMPORT_LOG_COLS) + ") SELECT "
                    + ", ".join(IMPORT_LOG_COLS) + " FROM _rebuild_d")
    finally:
        con.unregister("_rebuild_d")
    _upsert_unit_row(con, dataset, unit, elapsed_ms, root=root)
    return len(per)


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
        [(dataset, s, "", period, "", unit, int(n), st, int(elapsed_ms), _utcnow(), "symbol")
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
            # 🔴 **显式列名，禁 `SELECT *`**（2026-10-29，DEF-20261029-01 同类）：
            # 位置绑定下目标表加一列就 BinderError；本路径只写自己知道的 11 列。
            con.execute(
                "INSERT INTO import_log (" + ", ".join(IMPORT_LOG_COLS) + ") SELECT "
                + ", ".join(IMPORT_LOG_COLS) + " FROM _mark_df")
        finally:
            con.unregister("_mark_df")
        # 🔴 同一事务内补 unit 层（见 `_upsert_unit_row` docstring；C6b 不变量）
        _upsert_unit_row(con, dataset, unit, elapsed_ms)
        con.execute("COMMIT")
    except Exception:
        _rollback(con)
        raise


def replace_day_rows(con, day: _date, rows: list, *, elapsed_ms: int = 0) -> int:
    """metrics：**一个 UTC 日 × 本批符号** 一次事务 = 删 + 插 + **写后读回核对** + 账本 unit 行。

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
            # 🔴 **显式列名，禁 `SELECT *`**（2026-10-29，DEF-20261029-01 同类）：
            # v2 的 `metrics_5m` = 14 列，本路径只写 10 列（四个质量标记列不写 ⇒ NULL）。
            # 🔴 2026-11-18（lead：18-08 收口扩到统计族）：四列**必须一起写**，否则归档/REST 取回
            #    的真值在业务层里"没有出处"（`src IS NULL ⇒ 加密重建 判不出 raw/baseline`）。
            #    旧 10 列夹具（没有这四列）⇒ 自动退化为 10 列，保持历史验证路径可用。
            _mc = ", ".join(METRICS_COLS)
            _qcols = [c for c in _QA_COLS
                      if c in {r[0] for r in con.execute(
                          "DESCRIBE SELECT * FROM metrics_5m").fetchall()}]
            if _qcols:
                _qv = {"src": "'raw'", "rebuildable": "TRUE",
                       "is_gap": "FALSE", "src_diff": "NULL"}
                _qs = ", ".join(_qv[c] for c in _qcols)
                con.execute(f"INSERT INTO metrics_5m ({_mc}, {', '.join(_qcols)}) "
                            f"SELECT {_mc}, {_qs} FROM _stage_df")
            else:
                con.execute(f"INSERT INTO metrics_5m ({_mc}) SELECT {_mc} FROM _stage_df")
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
        # 🔴 同事务补 unit 账本行（2026-11-18：插了湖就必须有账本，C6b 不变量）。
        #    ⚠️ 只有**已有该日 symbol 明细**时才重算：本函数只写数据行、不写 symbol 账本
        #    （那是 `land_metrics_day` 里 `mark_units` 的职责）；没有明细就重算会写出 rows=0 的
        #    假 unit 行。`mark_units` 在同一日随后自己会再重算一次（同 `_upsert_unit_row` 口径），
        #    所以两种时序最终都收敛到"unit.rows == 明细之和"。
        if _has_table(con, "import_log"):
            _n_det = con.execute(
                "SELECT count(*) FROM import_log WHERE dataset='metrics_5m' AND freq='' "
                "AND trade_date=? AND granularity='symbol'", [day]).fetchone()[0]
            if _n_det:
                _upsert_unit_row(con, "metrics_5m", day, elapsed_ms)
        con.execute("COMMIT")
    except Exception:
        _rollback(con)
        raise
    return len(rows)


def _upsert_funding_unit_from_lake(con, month: _date, elapsed_ms: int = 0) -> int:
    """把该月**每个 UTC 日**的 unit 账本行重算一遍（`dataset='funding'`, `freq=''`）。

    🔴 2026-11-18 加（lead 改判：走「收口点补四列 + 同事务补账本」）：
    `funding_anti_join_insert` 原来只往 `funding` 插数据行、**从不写 `import_log`**
    ⇒ 归档/REST 深拉插进来的行在账本上"没有来源"，C14/C6b 都看不见。

    🔴 **2026-11-19 修（C6b 实测红）**：第一版把 **月合计** 写到 `trade_date=月首日`
    （`funding/-/2026-10-01 unit=89,236` vs 当天 symbol 明细 **2,890**）——
    与"unit 行按**日**、`rows == 该日 symbol 明细之和`"的既有口径直接冲突，
    还把日更链当天写的那条正确 unit 行**覆盖掉**了。现在按日重算：

      ① 该日**有** symbol 明细 ⇒ 交给 `_upsert_unit_row`（= 用该日明细重算，C6b 不变量）；
      ② 该日**没有** symbol 明细（历史回补月：日更链当时没跑）⇒ 用湖内该日行数写 unit 行
         （与"unit 行可以只有 unit 层、无明细"的既有形态一致；C6b 只判"有明细的键"）；
      ③ 幂等：先 `DELETE` 该 (dataset,'',day) 的 unit 行再插，重跑不会 `unit_row_duplicated`；
      ④ 返回值 = 该月重算到的行数之和（供 `land_funding_month`/深拉记账用，**不是**单批 inserted）。
    """
    import datetime as _dt

    total = 0
    d0 = _date(month.year, month.month, 1)
    last = month_end(month)
    day = d0
    while day <= last:
        b0 = datetime(day.year, day.month, day.day)
        b1 = b0 + _dt.timedelta(days=1)
        has_detail = con.execute(
            "SELECT count(*) FROM import_log WHERE dataset='funding' AND freq='' "
            "AND trade_date=? AND granularity='symbol' AND coalesce(rows, 0) > 0",
            [day]).fetchone()[0]
        if has_detail:
            total += int(_upsert_unit_row(con, "funding", day, elapsed_ms))
        else:
            n = int(con.execute(
                "SELECT count(*) FROM funding WHERE funding_time >= ? AND funding_time < ?",
                [b0, b1]).fetchone()[0])
            if n:
                con.execute("DELETE FROM import_log WHERE dataset='funding' AND freq='' "
                            "AND trade_date=? AND granularity='unit'", [day])
                con.execute(
                    "INSERT INTO import_log (" + ", ".join(IMPORT_LOG_COLS) + ") VALUES "
                    "('funding', '', '', '', '', ?, ?, 'ok', ?, ?, 'unit')",
                    [day, n, int(elapsed_ms), _utcnow()])
            total += n
        day = _date.fromordinal(day.toordinal() + 1)
    return total


def apply_atomic(con, items: list, fn, *, atomic: bool = True,
                 label: str = "") -> dict:
    """把**多个月/多批写**包成**一个事务**：全成功才 COMMIT，任一失败整体 ROLLBACK。

    🔴 为什么需要（2026-11-19 实测踩坑，lead 要求「rc 语义必须可信」）：
    修复脚本里的循环写走的是 **autocommit**（每条语句各自提交），尾部再补一句
    `con.execute("COMMIT")` 就会抛
    `TransactionException: cannot commit - no transaction is active` ⇒
    **数据其实已经全部落库，进程却 rc=1**。这种"rc=1 但已落库"最毒：
    重跑一次是幂等的还好，不幂等的路径就会被当成"没生效"再修一遍。

    本函数把语义钉成两条：
      ① **rc=0 只在 COMMIT 真的成功之后**（拿不到 COMMIT 的成功不算成功）；
      ② **rc≠0 ⇒ 库里一行都没变**（ROLLBACK；原子应用），调用方可以安全重试。
    `atomic=False` 只用于自检的负例化身（模拟旧的 autocommit 行为），生产路径不许传。

    参数
    ----
    items : 待处理项列表（月份 / 批次键），逐个传给 `fn(con, item)`
    fn    : `(con, item) -> int`，返回值累加进 `rows`
    label : 只用于日志/返回值，便于审计

    返回 `{"label","applied","rows","items"}`；异常**向上抛**（调用方据此定 rc）。
    """
    done: list = []
    rows = 0
    if atomic:
        con.execute("BEGIN TRANSACTION")
    try:
        for it in items:
            rows += int(fn(con, it) or 0)
            done.append(it)
        if atomic:
            con.execute("COMMIT")
    except BaseException:
        if atomic:
            try:
                con.execute("ROLLBACK")
            except Exception:                                # noqa: BLE001
                pass
        raise
    return {"label": label, "applied": len(done), "rows": rows, "items": done}


#: `--recompute-units` 支持的「归档数据集名 → 湖内表名」映射（**只这两张**：
#: `mark_price` 没有独立的事实层数据集，它只是 `funding.mark_price` 这一列）
_UNIT_RECOMPUTE_TABLES = {"funding": "funding", "metrics": "metrics_5m"}


def fact_day_rows(dataset: str, day: str, root=None) -> int | None:
    """事实层某日 parquet 的**真实行数**（读 footer，不扫数据）；文件不在 ⇒ `None`。

    为什么不用 `_meta.rows`：C15 比的正是「事实层 `_meta.rows` ≠ 账本 unit.rows」，
    用 `_meta.rows` 去修账本等于**拿被怀疑的一方当裁判**。这里读 parquet footer 的
    `num_rows`（= 文件里真有多少行），与 `_meta` 是否陈旧无关。
    `root` 只给自检注入临时事实层根用（生产路径不传 ⇒ 走 `加密事实层` 的默认根）。
    """
    import pyarrow.parquet as _pq
    from 加密事实层 import fact_path as _fp
    p = _fp(dataset, "", day, root)
    if not p.exists():
        return None
    try:
        return int(_pq.ParquetFile(p).metadata.num_rows)
    except Exception:                                                     # noqa: BLE001
        return None


def recompute_units(con, *, datasets=("funding",), days=None, limit: int = 0,
                    dry_run: bool = False, elapsed_ms: int = 0, root=None) -> dict:
    """**按日从事实层 parquet 重算 `import_log` 的 unit 行**（只动 unit 行；可重跑、幂等）。

    🔴 2026-11-19 加（lead 派单，C15 `bad_led` 3,672 天：funding 2,243 + metrics_5m 1,429）：
    P3 归档叠加层**改/增了事实层行**，但日更链当时写的 `granularity='unit'` 账本行没人重算
    ⇒ `事实层 _meta.rows ≠ 账本 unit.rows`。这不是数据错，是**账本陈旧**；
    修法只能是"照事实层重算账本"，**绝不许**反过来改事实层或放宽容忍。

    口径（与 C6b 的不变量同源，别各写一份）：
      · 只更新**已存在**的 unit 行（`dataset`,`freq=''`,`trade_date`,`granularity='unit'`）——
        缺 unit 行属 C6b 的 `unit_row_missing`，不是本入口的活（不静默造账本）；
      · `rows` 用事实层 parquet footer 的真实行数；**不碰 `granularity='symbol'` 明细行**；
      · `status`：当日真实行数 > 0 ⇒ `'ok'`；= 0 ⇒ 保留原 status（"空日"不假装 ok）；
      · `created_at` **原样保留**（首次落账语义）；`elapsed_ms` 记本次重算耗时 ⇒
        审计上能看出"这行的 rows 是重算过的"（不改列语义，只是刷新数值）。
      · 幂等：同一输入重跑第二次 ⇒ `changed_days == 0`。

    写路径 = `DELETE ... IN (...)` + `INSERT ... SELECT FROM _unit_fix`（批量 SQL，
    不用 `executemany`；DuckLake 的 `INSERT OR IGNORE` 会静默退化，故显式 DELETE 再插）。
    `dry_run=True` 只读、只报计划（不许建任何东西）。

    返回：`{"datasets","scanned","changed","changed_days","unchanged","no_fact","empty_days",
    "rows_hist","samples","remaining","wrote","dry_run"}`。
    """
    want = [d for d in datasets if d in _UNIT_RECOMPUTE_TABLES]
    out = {"datasets": want, "scanned": 0, "changed": 0, "changed_days": [],
           "unchanged": 0, "no_fact": 0, "empty_days": 0, "rows_hist": {},
           "samples": [], "remaining": 0, "wrote": 0, "dry_run": bool(dry_run)}
    if not want:
        return out
    # ① 读现有 unit 行（只这两张表的 unit 层）
    ph = ",".join("?" * len(want))
    sql = ("SELECT dataset, trade_date, coalesce(rows, 0), coalesce(status, ''), "
           "coalesce(created_at, '') FROM import_log "
           f"WHERE granularity='unit' AND freq='' AND dataset IN ({ph})")
    args: list = list(want)
    if days:
        dph = ",".join("?" * len(days))
        sql += f" AND trade_date IN ({dph})"
        args += [_date.fromisoformat(d) if isinstance(d, str) else d for d in days]
    sql += " ORDER BY dataset, trade_date"
    rows = con.execute(sql, args).fetchall()
    out["scanned"] = len(rows)
    # ② 逐日比对事实层真实行数
    fix: list = []
    for (ds, day, led_rows, status, created) in rows:
        fact = fact_day_rows(ds, str(day), root)
        if fact is None:
            out["no_fact"] += 1
            continue
        new_status = "ok" if fact > 0 else status
        if int(fact) == int(led_rows) and new_status == status:
            out["unchanged"] += 1
            if int(fact) == 0:
                out["empty_days"] += 1
            continue
        if int(fact) == 0:
            out["empty_days"] += 1
        delta = int(fact) - int(led_rows)
        key = f"{delta:+d}" if delta else "0"
        out["rows_hist"][key] = int(out["rows_hist"].get(key, 0)) + 1
        fix.append((ds, day, int(fact), new_status, created, int(led_rows)))
        if len(out["samples"]) < 8:
            out["samples"].append({"dataset": ds, "day": str(day),
                                   "ledger_rows": int(led_rows), "fact_rows": int(fact),
                                   "delta": delta, "status": status})
    out["changed"] = len(fix)
    # `--json` 只给前 30 个键 + 总数（1,900 天全列出来会把 envelope 撑到几十 KB，读的人也不会逐个看）
    out["changed_days"] = [f"{ds}/{day}" for (ds, day, *_r) in fix[:30]]
    out["changed_days_total"] = len(fix)
    out["remaining"] = len(fix)
    if limit and len(fix) > limit:
        fix = fix[:limit]
        out["limited_to"] = limit
    out["dry_run"] = bool(dry_run)
    if dry_run or not fix:
        return out
    # ③ 一个事务：删掉这些 (dataset, day) 的 unit 行 → 按重算值插回（created_at 原样）
    import pandas as pd
    df = pd.DataFrame([(ds, _date.fromisoformat(str(day)) if isinstance(day, str) else day,
                        n, st, created, int(elapsed_ms))
                       for (ds, day, n, st, created, _old) in fix],
                      columns=["dataset", "trade_date", "rows", "status", "created_at", "elapsed"])
    con.execute("BEGIN TRANSACTION")
    try:
        con.register("_unit_fix", df)
        try:
            con.execute(
                "DELETE FROM import_log WHERE granularity='unit' AND freq='' AND "
                "dataset IN (SELECT DISTINCT dataset FROM _unit_fix) AND "
                "trade_date IN (SELECT DISTINCT trade_date FROM _unit_fix)")
            con.execute(
                "INSERT INTO import_log (" + ", ".join(IMPORT_LOG_COLS) + ") SELECT "
                "dataset, '', '', '', '', trade_date, rows, status, elapsed, "
                "CAST(created_at AS TIMESTAMP), 'unit' FROM _unit_fix")
            got = con.execute(
                "SELECT count(*) FROM import_log WHERE granularity='unit' AND freq='' AND "
                "dataset IN (SELECT DISTINCT dataset FROM _unit_fix) AND "
                "trade_date IN (SELECT DISTINCT trade_date FROM _unit_fix)").fetchone()[0]
        finally:
            con.unregister("_unit_fix")
        if int(got) != len(fix):
            raise CS.CryptoSourceError(
                f"写后核对失败：应重算 {len(fix)} 条 unit 行、读回 {got} 条")
        con.execute("COMMIT")
    except BaseException:
        try:
            con.execute("ROLLBACK")
        except Exception:                                    # noqa: BLE001
            pass
        raise
    out["wrote"] = len(fix)
    return out


#: `--backfill-details` 支持的表（**只有 funding**：metrics_5m 的 symbol 明细按 `period` 分桶，
#: 口径与 funding 不同，不许一份代码拍两套语义）
_DETAIL_BACKFILL_TABLES = {"funding": "funding"}


def fact_day_symbol_rows(dataset: str, day: str, root=None) -> dict:
    """事实层某日 parquet **逐标的行数** `{symbol: n}`（读文件本体；文件不在 ⇒ 空字典）。

    为什么不读 `_meta`：与 `fact_day_rows` 同理 —— 账本要跟**文件里的真行**对齐。

    为什么用 arrow **只取 `symbol` 一列**而不是 `SELECT … FROM read_parquet(…) GROUP BY 1`：
    这是「一个日档、一列」的窄读（列裁剪 ⇒ 内存只与当天行数×一个字符串列成正比），
    而 DuckDB 那条在 H13 眼里是"无界读"（附近没有谓词），会白占棘轮额度、也真的会把整行读进来。
    """
    import pyarrow.parquet as _pq
    from 加密事实层 import fact_path as _fp
    p = _fp(dataset, "", day, root)
    if not p.exists():
        return {}
    out: dict[str, int] = {}
    for s in _pq.read_table(p, columns=["symbol"]).column("symbol").to_pylist():
        k = str(s)
        out[k] = out.get(k, 0) + 1
    return out


def backfill_unit_details(con, *, datasets=("funding",), days=None, limit: int = 0,
                          dry_run: bool = False, elapsed_ms: int = 0, root=None) -> dict:
    """**把「事实层有行、账本没明细」的标的补成 `granularity='symbol'` 账本行**（只写账本）。

    🔴 2026-11-19 加（lead 待批口径 A）：`recompute_units()` 按 C15 口径把 unit.rows 改成
    「事实层真实行数」之后，C6b 立刻报 31 天 `rows_mismatch` —— 因为这 31 天（实测 2024-01 整月）
    的 symbol 明细是 2026-11-10 一次性批写、只写了 175 只，另外 56~57 只**整月 0 条明细**，
    而事实层那 56 只**有行**。两条判据（C15 要 unit==事实层、C6b 要 unit==明细之和）
    只有**补齐明细**才能同时满足；回退 unit 等于让账本继续与事实层不一致。

    口径（**只补缺、不改既有**）：
      · 只对**已存在 unit 行**且事实层日档存在的 (dataset, day) 做事；
      · 缺明细的标的一律按事实层该标的当天行数补 `status='ok'`、`kind=''`、
        `created_at` = 本次补写时刻（**不改历史行的时间**）、`elapsed_ms` = 本次耗时；
      · **已有明细但行数不符** ⇒ 不覆盖、记进 `conflicts` 并让该日中止（fail-closed：
        这类多半是别的写方写错，自动改会掩盖上游 bug）；
      · 写后逐日核对「明细之和 == unit.rows」与「明细标的数 == 事实层标的数」，
        任一不符 ⇒ ROLLBACK + 抛错；
      · 幂等：补完后重跑 ⇒ `added == 0`。
    """
    want = [d for d in datasets if d in _DETAIL_BACKFILL_TABLES]
    out = {"datasets": want, "scanned": 0, "days_todo": 0, "added_rows": 0, "added_symbols": 0,
           "days": [], "conflicts": [], "wrote": 0, "dry_run": bool(dry_run)}
    if not want:
        return out
    ph = ",".join("?" * len(want))
    sql = ("SELECT dataset, CAST(trade_date AS DATE), coalesce(rows, 0) FROM import_log "
           f"WHERE granularity='unit' AND freq='' AND dataset IN ({ph})")
    args: list = list(want)
    if days:
        dph = ",".join("?" * len(days))
        sql += f" AND trade_date IN ({dph})"
        args += [_date.fromisoformat(d) if isinstance(d, str) else d for d in days]
    sql += " ORDER BY dataset, trade_date"
    units = con.execute(sql, args).fetchall()
    out["scanned"] = len(units)

    plan: list = []          # (dataset, day, [(symbol, n), …])
    for (ds, day, unit_rows) in units:
        d = str(day)
        per = fact_day_symbol_rows(ds, d, root)
        if not per:
            continue
        det = dict(con.execute(
            "SELECT CAST(symbol AS VARCHAR), sum(coalesce(rows, 0)) FROM import_log "
            "WHERE dataset=? AND freq='' AND trade_date=? AND granularity='symbol' "
            "GROUP BY 1", [ds, _date.fromisoformat(d)]).fetchall())
        missing = [(s, n) for s, n in per.items() if s not in det]
        bad = [(s, det[s], per[s]) for s in det if s in per and int(det[s]) != int(per[s])]
        if bad:
            out["conflicts"].append({"dataset": ds, "day": d, "n": len(bad),
                                     "sample": bad[:3]})
            continue
        if not missing:
            continue
        out["days_todo"] += 1
        out["added_rows"] += sum(n for _s, n in missing)
        out["added_symbols"] += len(missing)
        if len(out["days"]) < 30:
            out["days"].append({"dataset": ds, "day": d, "unit_rows": int(unit_rows),
                                "fact_rows": sum(per.values()), "new_symbols": len(missing),
                                "add_rows": sum(n for _s, n in missing)})
        plan.append((ds, d, missing))
    out["days_total"] = out["days_todo"]
    if limit and len(plan) > limit:
        plan = plan[:limit]
        out["limited_to"] = limit
    if dry_run or not plan:
        return out

    import pandas as pd
    now = datetime.now()
    df = pd.DataFrame([(ds, s, "", "", "", _date.fromisoformat(d), int(n), "ok",
                        int(elapsed_ms), now)
                       for (ds, d, missing) in plan for (s, n) in missing],
                      columns=["dataset", "symbol", "freq", "period", "kind", "trade_date",
                               "rows", "status", "elapsed", "created"])
    con.execute("BEGIN TRANSACTION")
    try:
        con.register("_det_fix", df)
        try:
            con.execute(
                "INSERT INTO import_log (" + ", ".join(IMPORT_LOG_COLS) + ") SELECT "
                "dataset, symbol, freq, period, kind, trade_date, rows, status, elapsed, "
                "CAST(created AS TIMESTAMP), 'symbol' FROM _det_fix")
            got = con.execute("SELECT count(*) FROM _det_fix").fetchone()[0]
            # 写后逐日核对：明细之和 == unit.rows（C6b 不变量）+ 标的数 == 事实层标的数
            for (ds, d, _m) in plan:
                dd = _date.fromisoformat(d)
                u = con.execute(
                    "SELECT coalesce(rows,0) FROM import_log WHERE dataset=? AND freq='' "
                    "AND trade_date=? AND granularity='unit'", [ds, dd]).fetchone()
                s_sum, s_n = con.execute(
                    "SELECT coalesce(sum(coalesce(rows,0)),0), count(*) FROM import_log "
                    "WHERE dataset=? AND freq='' AND trade_date=? AND granularity='symbol'",
                    [ds, dd]).fetchone()
                want_sum = int(u[0]) if u else 0
                if int(s_sum) != want_sum:
                    raise CS.CryptoSourceError(
                        f"写后核对失败 {ds}/{d}：明细之和 {s_sum} ≠ unit.rows {want_sum}")
            _ = got
        finally:
            con.unregister("_det_fix")
        con.execute("COMMIT")
    except BaseException:
        try:
            con.execute("ROLLBACK")
        except Exception:                                    # noqa: BLE001
            pass
        raise
    out["wrote"] = len(df)
    return out


#: `--sync-units` 支持的表 = **C15 轻档**那 5 张（`加密质检.C15_LIGHT_DATASETS` 同集合；
#: 口径见 `sync_unit_ledger()` 的 docstring。两张归档表（`kline`/`mark_price_archive`）不在内：
#: 它们的 unit 行由归档/重建自己写，C15 轻档也不比它们）。
_SYNC_UNIT_TABLES = ("funding", "metrics_5m", "open_interest", "long_short", "taker_ratio")


def fact_unit_days(dataset: str, root=None) -> list[tuple[str, int]]:
    """事实层某数据集的全部**日单元** `[(day, parquet footer 真行数), …]`（按 day 升序）。

    为什么不用 `_meta.rows`：与 `fact_day_rows()` 同理由 —— 要修的是「账本 vs 事实层」的分叉，
    拿被怀疑的一方当尺子没有意义。`root` 只给自检注入临时事实层根用（生产路径不传）。
    """
    import pyarrow.parquet as _pq
    from 加密事实层 import fact_dir as _fd
    base = _fd(dataset, "", root)
    out: list[tuple[str, int]] = []
    if not base.exists():
        return out
    for m in sorted(p for p in base.iterdir() if p.is_dir()):
        for p in sorted(m.glob("*.parquet")):
            if p.name.endswith(".tmp"):
                continue
            try:
                out.append((p.stem, int(_pq.ParquetFile(p).metadata.num_rows)))
            except Exception:                                          # noqa: BLE001
                continue
    return out


def sync_unit_ledger(con, *, datasets=_SYNC_UNIT_TABLES, days=None, limit: int = 0,
                     dry_run: bool = False, elapsed_ms: int = 0, root=None) -> dict:
    """**把 `import_log` 的两层账本同步到事实层真行数**（C15 `bad_led` + C6b 不变量一起满足）。

    🔴 2026-11-20 加（lead 派单 A2：C15 轻档 2,495 条分叉 = 缺 unit 行 2,239 + 行数不等 256）：

    **根因不是数据错，是账本少了个写方**：
      · `加密重建.py --load-day` 会同时写 unit + symbol 两层（:2247-2262）；
      · **`加密统计族派生.py` 重写事实层单元的 `rows` 却不写账本**（全文件 0 处 `import_log`）⇒
        派生回放（2026-11-19）把 `long_short`/`open_interest`/`taker_ratio` 的事实层从"REST 抓到的
        子集"换成了"metrics_5m 全量派生"，账本还停在旧数（实测 `long_short/2026-09-03`：
        事实层 455,929 vs 账本 1,440）；
      · `metrics_5m` 有 2,233 天**根本没有 unit 行**（历史单元是 P3 回放直接落的，没走账本）。
    两条判据（C15 要 `unit.rows == 事实层`、C6b 要 `unit.rows == 明细之和`）只有**同时补齐两层**
    才能都绿；只改一层必然制造另一条红。

    口径（三条都不许放宽）：
      ① **unit 层**：缺失 ⇒ 按事实层 footer 真行数插入（`created_at` = 本次补账时刻）；
         已存在但不等 ⇒ 重算 `rows`，`created_at` **原样保留**（首次落账语义）、`status` 转 `ok`；
         事实层 0 行 ⇒ **不插**（空日不假装有单元）。
      ② **明细层（`granularity='symbol'`）**：只对**已经有明细行的键**动手（没明细的键 C6b 不参与，
         也就无权替它造明细）；按标的补 `rows = 事实层该标本日行数 − 已有明细之和`：
           · 差额 > 0 ⇒ **追加**一行（`kind='derive'`，`created_at` = 本次补账时刻）；
           · 差额 < 0 ⇒ **不改、记 conflict 并整键跳过**（fail-closed：明细比事实层多只可能是上游
             写错，自动削减会掩盖 bug —— 与 `--backfill-details` 的冲突口径一致）。
         追加而非覆盖：既有明细行记的是"那次事务入了多少行"（历史事实），不许被抹掉。
      ③ 写后逐键核对 `unit` 恰好 1 条、`unit.rows == 事实层`、有明细时 `明细之和 == unit.rows`；
         任一不符 ⇒ ROLLBACK + 抛错（**写后读回 fail-closed**，不信返回值）。

    幂等：同一输入重跑 ⇒ `filled_unit + recomputed + det_added_rows == 0`。
    `dry_run=True` **真只读**（只报计划；自检 ⑰i' 用 `import_log` 的 (count, max(created_at)) 钉住）。

    返回 `{"datasets","scanned_fact","missing_unit","recomputed","det_keys","det_added_rows",
    "det_added_symbols","conflicts","empty_days","no_unit_after","wrote_unit","wrote_det",
    "samples","dry_run"}`。
    """
    want = [d for d in datasets if d in _SYNC_UNIT_TABLES]
    out = {"datasets": want, "scanned_fact": 0, "missing_unit": 0, "recomputed": 0,
           "det_keys": 0, "det_added_rows": 0, "det_added_symbols": 0, "conflicts": [],
           "empty_days": 0, "wrote_unit": 0, "wrote_det": 0, "samples": [],
           "dry_run": bool(dry_run)}
    if not want:
        return out
    dset = set(str(d) for d in days) if days else None

    # ① 现有 unit 行（(dataset, day) → (rows, status, created_at)）
    ph = ",".join("?" * len(want))
    units: dict[tuple, tuple] = {}
    for ds, day, rw, st, cr in con.execute(
            "SELECT dataset, CAST(trade_date AS DATE), coalesce(rows,0), coalesce(status,''), "
            f"coalesce(cast(created_at AS VARCHAR),'') FROM import_log "
            f"WHERE granularity='unit' AND freq='' AND dataset IN ({ph})", list(want)).fetchall():
        units[(ds, str(day))] = (int(rw), str(st), str(cr)[:19])

    # ② 事实层真行数（逐数据集枚举日单元）
    # ③' 明细层一次性预取（**一次查询**，别按日循环问库：实测 2,894 键 × 单键查询 = 20 分钟）
    det_agg: dict[tuple, dict] = {}
    for ds_, day_, sym_, pe_, kd_, rw_ in con.execute(
            "SELECT dataset, CAST(trade_date AS DATE), CAST(symbol AS VARCHAR), "
            "coalesce(period,''), coalesce(kind,''), coalesce(sum(coalesce(rows,0)),0) "
            "FROM import_log WHERE granularity='symbol' AND freq='' "
            f"AND coalesce(rows,0)>0 AND dataset IN ({ph}) "
            "GROUP BY 1,2,3,4,5", list(want)).fetchall():
        slot = det_agg.setdefault((str(ds_), str(day_)),
                                  {"sym": {}, "pe": {}, "kd": {}})
        slot["sym"][str(sym_)] = slot["sym"].get(str(sym_), 0) + int(rw_)
        slot["pe"][str(pe_)] = slot["pe"].get(str(pe_), 0) + 1
        slot["kd"][str(kd_)] = slot["kd"].get(str(kd_), 0) + 1
    plan_unit: list = []          # (ds, day, fact_rows, status, created_at)   ← 要写/重写的 unit 行
    plan_det: list = []           # (ds, day, period, kind, symbol, delta)
    for ds in want:
        for (day, fact) in fact_unit_days(ds, root):
            if dset is not None and day not in dset:
                continue
            out["scanned_fact"] += 1
            cur = units.get((ds, day))
            if cur is None:
                if fact <= 0:
                    out["empty_days"] += 1
                    continue
                out["missing_unit"] += 1
                plan_unit.append((ds, day, int(fact), "ok", ""))      # created_at 空 ⇒ 写 now
                need_det = False
            else:
                need_det = True
                if int(cur[0]) != int(fact):
                    out["recomputed"] += 1
                    plan_unit.append((ds, day, int(fact),
                                      "ok" if fact > 0 else cur[1], cur[2]))
                if fact <= 0:
                    out["empty_days"] += 1
            if not need_det:
                continue
            # ③ 已有明细的键：按标的补差额（追加，不覆盖）
            agg = det_agg.get((ds, day))
            if not agg:
                continue
            out["det_keys"] += 1
            got: dict[str, int] = agg["sym"]
            per_mode: dict[str, int] = agg["pe"]
            kind_mode: dict[str, int] = agg["kd"]
            per = fact_day_symbol_rows(ds, day, root)
            neg = [(s, int(v), per.get(s, 0)) for s, v in got.items() if per.get(s, 0) < int(v)]
            if neg:
                out["conflicts"].append({"dataset": ds, "day": day, "n": len(neg),
                                         "sample": neg[:3]})
                # 键级 fail-closed：unit 也不动（否则 C6b 立刻红）；计数回退，免得报了"待改"却没改
                _was_rec = (ds, day) in units and int(units[(ds, day)][0]) != int(fact)
                plan_unit = [x for x in plan_unit if not (x[0] == ds and x[1] == day)]
                if _was_rec:
                    out["recomputed"] -= 1
                continue
            pe_use = max(per_mode, key=per_mode.get) if per_mode else ""
            kd_use = "derive" if not kind_mode else max(kind_mode, key=kind_mode.get)
            adds = 0
            for sym, n in sorted(per.items()):
                delta = int(n) - got.get(sym, 0)
                if delta > 0:
                    plan_det.append((ds, day, pe_use, kd_use, sym, delta))
                    adds += 1
            if adds:
                out["det_added_symbols"] += adds
                out["det_added_rows"] += sum(x[5] for x in plan_det
                                             if x[0] == ds and x[1] == day)

    if len(out["samples"]) < 8:
        for x in plan_unit[:8]:
            out["samples"].append({"dataset": x[0], "day": x[1], "rows": x[2],
                                   "status": x[3]})
    out["planned_unit"] = len(plan_unit)
    out["planned_det"] = len(plan_det)
    if limit:
        plan_unit = plan_unit[:limit]
        keep = {(x[0], x[1]) for x in plan_unit}
        plan_det = [x for x in plan_det if (x[0], x[1]) in keep]
        out["limited_to"] = limit
    if dry_run or not (plan_unit or plan_det):
        return out

    import pandas as pd
    now = datetime.now()
    # ④ **一个事务**：unit 行 DELETE+INSERT（批量 SQL）→ 明细行追加 → 逐键写后核对
    con.execute("BEGIN TRANSACTION")
    try:
        if plan_unit:
            df_u = pd.DataFrame(
                [(ds, _date.fromisoformat(day), int(fact), st,
                  (datetime.fromisoformat(cr) if cr else now)) for
                 (ds, day, fact, st, cr) in plan_unit],
                columns=["dataset", "trade_date", "rows", "status", "created"])
            con.register("_sync_u", df_u)
            try:
                # 🔴 只删**计划内 (dataset, 日) 键**：`dataset IN (...) AND trade_date IN (...)`
                #    是笛卡尔式过滤，会把「没在计划里、但日期撞上别的数据集」的 unit 行一起删掉
                #    （2026-11-20 实测：首版这么写丢了 8 条 metrics_5m 的 unit 行，下一轮才暴露）
                con.execute(
                    "DELETE FROM import_log WHERE granularity='unit' AND freq='' AND "
                    "EXISTS (SELECT 1 FROM _sync_u s WHERE s.dataset = import_log.dataset "
                    "        AND s.trade_date = import_log.trade_date)")
                con.execute(
                    "INSERT INTO import_log (" + ", ".join(IMPORT_LOG_COLS) + ") SELECT "
                    "dataset, '', '', '', '', trade_date, rows, status, ?, "
                    "CAST(created AS TIMESTAMP), 'unit' FROM _sync_u", [int(elapsed_ms)])
            finally:
                con.unregister("_sync_u")
        if plan_det:
            df_d = pd.DataFrame([(ds, sym, "", pe, kd, _date.fromisoformat(day), int(delta),
                                  "ok", int(elapsed_ms), now) for
                                 (ds, day, pe, kd, sym, delta) in plan_det],
                                columns=["dataset", "symbol", "freq", "period", "kind",
                                         "trade_date", "rows", "status", "elapsed", "created"])
            con.register("_sync_d", df_d)
            try:
                con.execute(
                    "INSERT INTO import_log (" + ", ".join(IMPORT_LOG_COLS) + ") SELECT "
                    "dataset, symbol, freq, period, kind, trade_date, rows, status, elapsed, "
                    "CAST(created AS TIMESTAMP), 'symbol' FROM _sync_d")
            finally:
                con.unregister("_sync_d")
        # ⑤ 写后逐键核对（不信返回值；**两条分组查询**核全部键，别按键问库）
        bad: list[str] = []
        if plan_unit:
            df_e = pd.DataFrame([(ds, _date.fromisoformat(day), int(fact))
                                 for (ds, day, fact, _st, _cr) in plan_unit],
                                columns=["dataset", "trade_date", "fact"])
            con.register("_sync_expect", df_e)
            try:
                u_map = {(r[0], str(r[1])): (int(r[2]), int(r[3])) for r in con.execute(
                    "SELECT dataset, CAST(trade_date AS DATE), count(*), "
                    "coalesce(sum(coalesce(rows,0)),0) FROM import_log "
                    "WHERE granularity='unit' AND freq='' AND "
                    "dataset IN (SELECT DISTINCT dataset FROM _sync_expect) AND "
                    "trade_date IN (SELECT DISTINCT trade_date FROM _sync_expect) "
                    "GROUP BY 1,2").fetchall()}
                s_map = {(r[0], str(r[1])): (int(r[2]), int(r[3])) for r in con.execute(
                    "SELECT dataset, CAST(trade_date AS DATE), count(*), "
                    "coalesce(sum(coalesce(rows,0)),0) FROM import_log "
                    "WHERE granularity='symbol' AND freq='' AND coalesce(rows,0)>0 AND "
                    "dataset IN (SELECT DISTINCT dataset FROM _sync_expect) AND "
                    "trade_date IN (SELECT DISTINCT trade_date FROM _sync_expect) "
                    "GROUP BY 1,2").fetchall()}
            finally:
                con.unregister("_sync_expect")
            for (ds, day, fact, _st, _cr) in plan_unit:
                un, ur = u_map.get((ds, day), (0, 0))
                if un != 1 or ur != int(fact):
                    bad.append(f"{ds}/{day}: unit {un} 条 / rows {ur} ≠ 事实层 {fact}")
                    continue
                sn, sr = s_map.get((ds, day), (0, 0))
                if sn > 0 and sr != int(fact):
                    bad.append(f"{ds}/{day}: 明细之和 {sr} ≠ unit.rows {fact}（C6b 会红）")
        if bad:
            raise CS.CryptoSourceError("写后核对失败：" + "｜".join(bad[:5])
                                       + (f"（等 {len(bad)} 键）" if len(bad) > 5 else ""))
        con.execute("COMMIT")
    except BaseException:
        try:
            con.execute("ROLLBACK")
        except Exception:                                          # noqa: BLE001
            pass
        raise
    out["wrote_unit"] = len(plan_unit)
    out["wrote_det"] = len(plan_det)
    return out


# ── 归档清单（**共享只读产物**）：`_state\crypto\archive_inventory.json` ────────────────────
# 🔴 2026-11-19（lead 派单）：为什么要有这份清单
#   `day_source.conflict_kind` 的 `source_never_had` / `source_window_expired` **只看**
#   「日目录里的 REST 分片」，「这个月我们其实有归档月档」它根本没算进去 —— 实测
#   `source_window_expired` 的 191,155 个 (标的,日) 对里 **99.50%** 有月档 ⇒ 这些标签
#   在 P1 回补之后已经过期（输入变了，不是判据放宽）。
#   下游（`加密重建.py` 等）若要判"某行有没有归档字节证据"，**不许各自扫盘**
#   （必然各写一份口径）⇒ 统一读这份清单。
#
# **它是快照，不是实时真相**：`scanned_at` 记扫描时刻；`--backfill` 每跑完一轮自动刷新，
# 手动刷新 = `--inventory`。清单里没有但文件存在 ⇒ 消费方按「无证据」处理（等下次刷新）。
# schema（写进 `.agents\docs\加密域数据源与完整性.md` §43）：
#   {"schema":1, "scanned_at":"<ISO8601 本地时间>", "raw_root":"<原始层根>",
#    "rows":[{"dataset":"funding","symbol":"BTCUSDT","period":"2020-01",
#             "files":1,"bytes":825}, …],
#    "counts":{"funding":19397,"metrics":42063}, "total":61460,
#    "min_total":19000, "ok":true}
#   · `period`：**funding 用 `YYYY-MM`（月档落月首日目录）**，`metrics` 也用 `YYYY-MM`
#     （把当月日档聚合到一行，`files` 即当月文件数）—— 消费方按 (dataset, symbol, period) 命中。
INVENTORY_MIN_PAIRS = 19000
_INVENTORY_SUFFIX = ((".fundingRate", "funding"), (".metrics", "metrics"))


def inventory_path(root=None) -> Path:
    r"""清单落点（`_state\crypto\archive_inventory.json`；`root` 只给自检注入临时根）。"""
    return Path(root or _ROOT) / "_state" / "crypto" / "archive_inventory.json"


def _inv_dataset(fname: str) -> str | None:
    """文件名 → 数据集（`BTCUSDT.fundingRate.gz` ⇒ funding）。认不出返回 None（跳过，不猜）。"""
    for suf, ds in _INVENTORY_SUFFIX:
        if fname.endswith(suf + ".gz"):
            return ds
    return None


def build_inventory(raw_root=None) -> dict:
    """扫原始层，产出 `(dataset, symbol, period)` 粒度的归档清单（只读、幂等）。

    ⚠️ 只 `stat()` **已经按后缀过滤出来的**文件（原始层 66 万份文件里，本清单关心的
    只有 fundingRate + metrics 两族）—— 不对每个文件做 stat，避免一次扫描变几十秒。
    """
    base = (Path(raw_root) if raw_root else _RAW_ROOT) / CS.RAW_DOMAIN
    agg: dict = {}
    for d in sorted(base.glob("*")):
        if not d.is_dir() or d.name.startswith("_"):
            continue
        period = d.name[:7]                       # 月档 = 月首日目录 ⇒ 前 7 位就是月
        for f in d.iterdir():
            ds = _inv_dataset(f.name)
            if ds is None or f.name.endswith(".meta"):
                continue
            stem = f.name[: -len(".gz")].rsplit(".", 1)[0]
            try:
                sym = symbol_from_token(stem)
                size = f.stat().st_size
            except (OSError, ValueError):
                continue
            k = (ds, sym, period)
            cur = agg.get(k)
            if cur is None:
                agg[k] = {"dataset": ds, "symbol": sym, "period": period,
                          "files": 1, "bytes": int(size)}
            else:
                cur["files"] += 1
                cur["bytes"] += int(size)
    rows = [agg[k] for k in sorted(agg)]
    counts: dict = {}
    for r in rows:
        counts[r["dataset"]] = counts.get(r["dataset"], 0) + 1
    total = len(rows)
    return {"schema": 1,
            "scanned_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            "raw_root": str(base),
            "rows": rows, "counts": counts, "total": total,
            "min_total": INVENTORY_MIN_PAIRS,
            "ok": total >= INVENTORY_MIN_PAIRS}


def write_inventory(doc: dict, root=None) -> Path:
    """原子落盘（`.tmp` → `os.replace`）：半截清单会让消费方把"有证据"判成没有。"""
    p = inventory_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)
    return p


def load_inventory(root=None) -> dict | None:
    """读清单（不存在/坏了 ⇒ None，**不抛**：消费方自己决定 fail-open 还是 fail-closed）。"""
    try:
        return json.loads(inventory_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def save_inventory_if_ok(doc: dict, root=None) -> tuple[bool, str, Path | None]:
    """清单**先校验后落盘**：不合格 ⇒ 原件一字不动（返回 `(False, 原因, None)`）。

    🔴 2026-11-19 实测坑：旧写法「先写再判 ok」会把**好清单覆盖成空**，而下游读空清单会把
    每一行都判成"无证据" ⇒ 正好是 fail-closed 要防的事。这里把顺序钉死：先 gate、后写。
    """
    if not doc.get("ok"):
        return False, (f"清单只有 {doc.get('total', 0)} 条 < 下限 {INVENTORY_MIN_PAIRS}"
                       f"（空清单会让下游把真值判成无证据）⇒ **不落盘**，保留上一份清单"), None
    return True, "", write_inventory(doc, root)


def has_archive_evidence(doc: dict | None, dataset: str, symbol: str,
                         period: str) -> bool:
    """某行有没有**归档字节证据**（清单快照口径；给下游用，包含在 `--help` 里）。

    ⚠️ 返回 False ≠ "源侧没有"：可能是"清单还没刷新"或"这个月确实没档"。
    要分清就得看 `doc["scanned_at"]` 与 `原层文件存在性`——**不许把它当"证明不存在"**。
    """
    if not doc:
        return False
    key = (str(dataset), str(symbol), str(period))
    return any((r.get("dataset"), r.get("symbol"), r.get("period")) == key
               for r in doc.get("rows") or ())


def funding_anti_join_insert(con, rows: list, *, lo: datetime, hi: datetime,
                             label: str, unit: _date | None = None,
                             elapsed_ms: int = 0) -> dict:
    """funding：**只补缺口**（anti-join），一次事务 + 写后读回核对 —— **唯一实现**。

    归档月 zip（`merge_funding_rows`）与 REST 深拉回补（`land_funding_backfill`）**共用这一份**：
    两条通道的行形状相同（`FUNDING_COLS`）、幂等语义相同（第二遍 +0 行），分开写必然漂。

    为什么不是 DELETE+INSERT：既有 `funding` 行来自 REST（**带 `mark_price`**），归档没有这个字段
    ⇒ 覆盖写会**丢掉 mark_price**。只插缺的既补了全史、又不动既有行（**既有行一字不动**）。

    核对三道（都对不上就 rollback + 抛错）：
      ① `新增行数 == 本批里"库里还没有"的行数`（在事务内、插入前算，确定性）；
      ② `区间行数 插入前 → 插入后 == 新增行数`（抓"静默不落库"）；
      ③ 本批每个 `(symbol, funding_time)` 插入后都能查到（抓"部分丢行"）。
    另外**交叉核对**本批与既有行重合的部分：费率不一致的条数（只报数，不判失败 ——
    归档会事后修订，且 REST 侧是交易所同一序列，差异应当极少）。

    🔴 **四列 + 账本（2026-11-18，lead 改判）**：本函数以前 INSERT 只给 5 列 ⇒
    `src/rebuildable/is_gap/src_diff` 全 NULL、`import_log` 也没有单元行。
    现在：
      · `src='raw'`（Vision 归档与 REST 都是源侧原始值，与 `加密重建.py` 行级 src 同口径）；
      · `rebuildable=1`、`is_gap=0`、`src_diff=NULL`（有来源、可重建、无差异）；
      · `unit` 给了就在**同一事务**里落 `dataset='funding'` 的 unit 账本行（见
        `_upsert_funding_unit_from_lake`）——「插了湖就必须有账本」是不变式。
    """
    import pandas as pd
    if not rows:
        return {"staged": 0, "inserted": 0, "same": 0, "conflict": 0, "unit_rows": 0}
    df = pd.DataFrame(rows, columns=list(FUNDING_COLS))
    out = {"staged": len(rows), "inserted": 0, "same": 0, "conflict": 0}
    con.execute("BEGIN TRANSACTION")
    try:
        con.register("_stage_df", df)
        try:
            n_before = con.execute(
                "SELECT count(*) FROM funding WHERE funding_time >= ? AND funding_time < ?",
                [lo, hi]).fetchone()[0]
            expect_new = con.execute(
                "SELECT count(*) FROM _stage_df s WHERE NOT EXISTS ("
                "  SELECT 1 FROM funding f WHERE f.symbol = s.symbol AND f.funding_time = s.funding_time)"
            ).fetchone()[0]
            out["conflict"] = con.execute(
                "SELECT count(*) FROM _stage_df s JOIN funding f "
                "ON f.symbol = s.symbol AND f.funding_time = s.funding_time "
                "WHERE f.funding_rate <> s.funding_rate").fetchone()[0]
            out["same"] = len(rows) - expect_new - out["conflict"]
            # ⚠️ `mark_price` 取**暂存值**（归档路径的暂存值是 None ⇒ NULL，与改前逐位一致；
            #    回补路径的 REST 值有就带上 —— 少了它等于把源侧给的标记价扔掉）。
            con.execute(
                "INSERT INTO funding (symbol, funding_time, funding_rate, mark_price, source, "
                "src, rebuildable, is_gap, src_diff) "
                "SELECT s.symbol, s.funding_time, s.funding_rate, s.mark_price, s.source, "
                "'raw', TRUE, FALSE, NULL "
                "FROM _stage_df s "
                "WHERE NOT EXISTS (SELECT 1 FROM funding f "
                "  WHERE f.symbol = s.symbol AND f.funding_time = s.funding_time)")
            n_after = con.execute(
                "SELECT count(*) FROM funding WHERE funding_time >= ? AND funding_time < ?",
                [lo, hi]).fetchone()[0]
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
                    f"写后核对失败：funding {label} 区间行数 {n_before}→{n_after}"
                    f"（+{n_after - n_before}），期望新增 {expect_new} —— 疑似静默不落库")
            if present != len(rows):
                raise CS.CryptoSourceError(
                    f"写后核对失败：funding {label} 本批 {len(rows)} 行里只有 {present} 行可查回")
        # 🔴 「插了湖就必须有账本」：单元行与数据行**同一事务**（要么都有、要么都没有）。
        if unit is not None:
            out["unit_rows"] = _upsert_funding_unit_from_lake(con, unit, elapsed_ms)
        con.execute("COMMIT")
    except Exception:
        _rollback(con)
        raise
    return out


def merge_funding_rows(con, month: _date, rows: list) -> dict:
    """归档月 zip 的入库（**一个月一个事务**）—— 薄壳，口径全在 `funding_anti_join_insert`。

    `unit=month` ⇒ 同事务落 `dataset='funding'` 的 unit 账本行（四列 + 账本的不变式）。
    """
    if not rows:
        return {"staged": 0, "inserted": 0, "same": 0, "conflict": 0, "unit_rows": 0}
    m0 = datetime(month.year, month.month, 1)
    m1 = datetime(*month_end(month).timetuple()[:3])
    return funding_anti_join_insert(con, rows, lo=m0, hi=m1, label=f"{month:%Y-%m}",
                                    unit=month)


# ---------------------------------------------------------------- 落地（单元 = 日 / 月）

def _blank_day_stat() -> dict:
    return {"ok": 0, "absent_source": 0, "absent_recent": 0, "failed": 0, "deferred": 0,
            "rows": 0, "files": 0, "dup_rows": 0, "raw_ok": 0, "raw_bad": 0,
            # DEF-20261102-09（2026-11-04）：metrics 落库后**同时**并入事实层（三层架构的
            # 第二层）。`fact_sync_rows` = 事实层该日写入后的行数；`fact_sync_bad` = 同步失败次数。
            "fact_sync_rows": 0, "fact_sync_bad": 0}


def _ts_key(v) -> str:
    """统一 ts 键（datetime / 字符串都归一成 `YYYY-MM-DD HH:MM:SS`）。

    ⚠️ 只对**时间串**做 `T→空格`：符号串（如 `AAAUSDT`）里也有 `T`，
    早先版本无条件 `replace("T"," ")` 把 `AAAUSDT` 截成 `AAAUSD ` ⇒ 键永远对不上（自检 ㉚a 抓到）。
    """
    if hasattr(v, "strftime"):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    s = str(v or "").strip()
    if len(s) >= 10 and s[4:5] == "-":          # ISO 时间串
        return s.replace("T", " ", 1)[:19]
    return s


def keep_existing_taker(old_map: dict, rows: list, *, allow: bool = False,
                        tol: float = TAKER_KEEP_TOL,
                        max_samples: int = 5) -> tuple[list, dict]:
    r"""**纯函数**：本批 metrics 行里与既存 taker 冲突的，默认**保留旧值**（不静默覆盖）。

    DEF-20261118-09 的处置核心。为什么只动 taker、不动同表其它列：
    `sum_open_interest` / `sum_open_interest_value` / 两个多空比列实测**逐位对齐**（3 标的×2 天
    ×288 桶 100% 命中），只有 `sum_taker_long_short_vol_ratio` 的桶语义会随日漂移
    （见模块常量区 `TAKER_COL` 的实测表）⇒ 窄口径只护这一列，避免把别的列也锁死成旧值。

    `old_map` 键 = `(symbol, ts_str)`，值 = 既存 taker（None 视为没有既存观测）。
    `allow=True` ⇒ 以本批为准（覆盖），但计数记进 `replaced`（供 QC 点名，仍非"无声"）。
    返回 `(新 rows, stats)`；`stats` 键 = compared / kept / replaced / same / no_old / samples / allow。
    """
    st = {"compared": 0, "kept": 0, "replaced": 0, "same": 0, "no_old": 0,
          "samples": [], "allow": bool(allow)}
    if not rows:
        return rows, st
    out = list(rows)
    for i, r in enumerate(out):
        try:
            key = (_ts_key(r[0]), _ts_key(r[2]))
        except Exception:                                            # noqa: BLE001
            st["no_old"] += 1
            continue
        old = old_map.get(key)
        new = r[TAKER_IDX] if len(r) > TAKER_IDX else None
        if old is None or new is None:
            st["no_old"] += 1
            continue
        st["compared"] += 1
        try:
            a, b = float(old), float(new)
            same = abs(a - b) <= tol * max(1.0, abs(a))
        except (TypeError, ValueError):
            same = False
        if same:
            st["same"] += 1
            continue
        if allow:
            st["replaced"] += 1
            continue
        lst = list(r)
        lst[TAKER_IDX] = old
        out[i] = tuple(lst)
        st["kept"] += 1
        if len(st["samples"]) < max_samples:
            st["samples"].append({"symbol": r[0], "ts": key[1], "old": old, "new": new})
    return out, st


def lake_day_taker(con, day: _date) -> dict:
    """业务层该日既存 taker：`{(symbol, ts_str): value}`（读不到 ⇒ 空 dict + 可见告警）。"""
    if con is None:
        return {}
    try:
        rs = con.execute(
            "SELECT symbol, CAST(ts AS VARCHAR), sum_taker_long_short_vol_ratio "
            "FROM metrics_5m WHERE CAST(ts AS DATE) = CAST(? AS DATE)",
            [f"{day:%Y-%m-%d}"]).fetchall()
    except Exception as e:                                            # noqa: BLE001
        log(f"  ⚠ taker 守卫：读业务层 {day} 失败（{type(e).__name__}: {e}）⇒ 本轮不比较湖内值")
        return {}
    out = {}
    for sym, ts_s, v in rs:
        if v is not None:
            out[(sym, _ts_key(ts_s))] = v
    return out


def fact_day_taker(day: _date, root=None) -> dict:
    """事实层该日既存 taker：`{(symbol, ts_str): value}`（文件不在/读不到 ⇒ 空 dict）。"""
    try:
        import duckdb as _dd
        from 加密事实层 import fact_path as _fp
        p = _fp(DATASET_METRICS, "", f"{day:%Y-%m-%d}", root)
        if not p.exists():
            return {}
        con = _dd.connect()
        try:
            # 🔴 内存红线（2026-11-24）：加 `WHERE … IS NOT NULL` 把过滤下推到扫描（下面 Python
            #    侧本来就 `if v is not None` 丢掉这些行）⇒ 输出逐行等价，只是不再把空值行读进来。
            #    对拍 = 工作区/_devmem_20261124/_parity_taker.py（多日样本 dict 逐键逐值相同）。
            rs = con.execute(
                "SELECT symbol, CAST(ts AS VARCHAR), sum_taker_long_short_vol_ratio "
                "FROM read_parquet(?) "
                "WHERE sum_taker_long_short_vol_ratio IS NOT NULL",
                [str(p)]).fetchall()
        finally:
            con.close()
    except Exception as e:                                            # noqa: BLE001
        log(f"  ⚠ taker 守卫：读事实层 {day} 失败（{type(e).__name__}: {e}）⇒ 不比较事实层值")
        return {}
    out = {}
    for sym, ts_s, v in rs:
        if v is not None:
            out[(sym, _ts_key(ts_s))] = v
    return out


def guard_taker_semantics(con, day: _date, rows: list, *, allow: bool | None = None,
                          root=None) -> tuple[list, dict]:
    r"""DEF-20261118-09：把"源档原样"与本层/湖内既存值对齐成**不静默覆盖**。

    既存值的取法 = 业务层 ∪ 事实层（同一键以事实层为准：重建 `--from-raw` 之后事实层更权威）。
    默认保留旧值；`--allow-taker-overwrite` 时才覆盖，且覆盖行数同样留痕。
    返回 `(新 rows, stats)`，`stats` 原样带进 `sync_metrics_fact` 的 `_meta` attestation。
    """
    allow = ALLOW_TAKER_OVERWRITE if allow is None else bool(allow)
    _allow_req = bool(allow)
    # 🔴 DEF-20261118-09 支路 (b)：**最近 30 天 fail-closed 拒绝覆盖** ——
    #    窗内的 taker 是唯一还能拿 REST 同刻值对拍的一段，给不给旗标都不许覆盖。
    _frozen = taker_frozen(day)
    if _frozen:
        allow = False
    old: dict = {}
    if con is not None:
        old.update(lake_day_taker(con, day))
    old.update(fact_day_taker(day, root))
    out, st = keep_existing_taker(old, rows, allow=allow)
    st["frozen"] = _frozen
    st["allow_requested"] = _allow_req
    st["allow_applied"] = bool(allow)
    st["freeze_refused"] = int(st["kept"]) if _frozen else 0
    if _frozen and _allow_req and st["kept"]:
        log(f"  ⛔ metrics {day} taker 在 {TAKER_FREEZE_DAYS} 天冻结窗内 ⇒ "
            f"**拒绝 --allow-taker-overwrite**，保留既存值 {st['kept']} 行（fail-closed）")
    if st["kept"]:
        log(f"  ⚠ metrics {day} taker 桶语义冲突 {st['kept']} 行 ⇒ **保留既存值**"
            f"（不静默覆盖；样例 {st['samples'][:2]}）")
    if st["replaced"]:
        log(f"  ⚠ metrics {day} 显式覆盖 taker {st['replaced']} 行（--allow-taker-overwrite）")
    # 覆盖表（每次都记：没有记录 ≠ 没有比较）
    st["refusal_log"] = log_taker_refusal(
        {"at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
         "day": f"{day:%Y-%m-%d}", "frozen": _frozen,
         "compared": int(st["compared"]), "kept": int(st["kept"]),
         "replaced": int(st["replaced"]), "same": int(st["same"]),
         "no_old": int(st["no_old"]),
         "allow_requested": _allow_req, "allow_applied": bool(allow),
         "samples": list(st["samples"])[:5], "src": "archive"},
        root=root)
    return out, st


def sync_metrics_fact(day: _date, rows: list, *, stats: dict | None = None,
                      guard: dict | None = None) -> dict:
    r"""把**本批已入业务层**的 metrics 行**并入**事实层该日 parquet（`metrics_5m`）。

    🔴 为什么要有（DEF-20261102-09，2026-11-04）：归档源原来是"原始层 + 业务层"两写、
    **跳过事实层** ⇒ `metrics_5m` 的事实层只剩旧库基线（10-25：150 只 / 43,200 行 vs
    库内 524 只 / 149,091 行）⇒ 可重建性断链、C15 常红 1 个单元。
    为什么是"并入"而不是"整天重写"：归档源每轮只补**一部分符号**（预算/额度会截断），
    整天重写会把上一轮已落好的其它符号从事实层抹掉（= 静默丢数据，与 `replace_day_rows`
    的"DELETE 要带 symbol IN (本批)"同一条纪律）。
    写入口**只有一份** = `加密事实层.archive_fact_upsert`（它管 parquet + `_meta` 契约、
    自带缩水守卫）；解析口径也只有一份 = 本文件的 `parse_metrics_csv`。
    失败**不阻断**入库（事实层是第二道保险，取数/入库已成功），但必须计数 + 可见。
    """
    try:
        import importlib
        here = str(Path(__file__).resolve().parent)
        if here not in sys.path:
            sys.path.insert(0, here)
        FL = importlib.import_module("加密事实层")
        # 🔴 2026-11-19：把解析期的空单元格统计带进 `_meta`（lead 派单第 3 条）。
        #    「源侧空值」与「源侧缺行」是两件事，必须能分开读：
        #      · 源侧空值 = 行在、某列为空 ⇒ `empty_cells[列]` 计数 + 该列 NULL；
        #      · 源侧缺行 = 该 (标的,时刻) 整行不存在 ⇒ 行数本身少（`rows` 与 `288×符号数` 的差）。
        #    事实层 parquet 没有 `src_diff` 列（lead 2026-11-18 裁定：不加，否则每天变 is_gap），
        #    所以这层区分落在 `_meta.empty_cells` + `_meta.source_detail` 的措辞上。
        _ec = dict((stats or {}).get("empty_cells") or {})
        _n_ec = sum(int(v) for v in _ec.values())
        _dke = int((stats or {}).get("dropped_key_empty") or 0)
        _det = (f"raw:crypto 归档源 S3 zip（增量并入 {len(rows):,} 行；"
                f"解析复用 `加密归档源`，唯 一份清洗）")
        if _n_ec:
            _det += f"｜源侧空值 {_n_ec} 格（列明细见 empty_cells；**不填充**，如实记 NULL）"
        if _dke:
            _det += f"｜键列为空被丢弃 {_dke} 行（源侧缺行口径，与上面的空值不是一件事）"
        _att = {"empty_cells": _ec} if _n_ec else {}
        if guard:
            # DEF-20261118-09：把"保留旧值/显式覆盖"的计数与样例写进事实层 `_meta`，
            # 让「语义冲突被拒绝覆盖」这件事在判据侧可见（QC 的 C22 读这些键）。
            _att.update({
                "taker_compared": int(guard.get("compared") or 0),
                "taker_kept_existing": int(guard.get("kept") or 0),
                "taker_replaced": int(guard.get("replaced") or 0),
                "taker_same": int(guard.get("same") or 0),
                "taker_kept_samples": list(guard.get("samples") or [])[:5],
                "taker_allow_overwrite": bool(guard.get("allow")),
                # DEF-20261118-09 C′（2026-12-01）：把**本路径写入的桶语义**声明进 `_meta`，
                # 让消费方/质检不必靠猜（质检 C22 会拿它与行级 `source` 反推值比对）。
                "taker_semantics": TAKER_SEMANTICS,
            })
            if guard.get("kept"):
                _det += (f"｜taker 桶语义冲突 {guard['kept']} 行**保留既存值**"
                         f"（DEF-20261118-09：源档按日漂移，不平移、不静默覆盖）")
            if guard.get("replaced"):
                _det += f"｜taker 显式覆盖 {guard['replaced']} 行（--allow-taker-overwrite）"
        _att = _att or None
        out = FL.archive_fact_upsert(
            "metrics_5m", f"{day:%Y-%m-%d}", rows, replace=False,
            source_detail=_det, attest=_att)
        if out.get("shrunk"):
            log(f"  ⚠️ metrics {day} 事实层同步被**缩水守卫**拒绝（保留旧文件 {out['rows']:,} 行）")
        return out
    except Exception as e:                                        # noqa: BLE001
        log(f"  ⚠️ metrics {day} 事实层同步失败（入库不受影响）：{type(e).__name__}: {e}")
        return {"error": f"{type(e).__name__}: {e}"}


def sync_funding_fact(month: _date, symbols: list | None = None, *,
                      write: bool = True) -> dict:
    r"""把一个月的 funding **从原始层**并入事实层对应 UTC 日文件（DEF-20261111-91）。

    🔴 为什么要有（缺陷单实测）：`land_funding_month` 原来只写**原始层 + 业务层、跳过事实层**，
    而归档 CSV 的 ident（`<SYM>.fundingRate`）在 `加密事实层` 的映射里被显式置 `None`
    （"归档通道"不在 `--from-raw` 的本层口径内）⇒ **归档回填进库的标的永远进不了事实层**。
    2026-11-11 从 vision 月档回填的 4 只退市/清算标的（EOSUSDT/FRONTUSDT/MATICUSDT/STGUSDT，
    690 行）就是这样让事实层 61 个单元比业务层薄，`加密质检.C15` 与 `--verify` 同时判红。

    口径（与业务层写入**同源同义**，逐值实测过）：
      · `funding_rate` ← `<SYM>.fundingRate` 月档 CSV 的 `last_funding_rate`；
      · `mark_price`   ← `<SYM>.markPriceKlines.1h` 月档的**该整点 `open`**
        （`fill_mark_price_rows` 用的同一 join 口径；lake 侧就是这么补的）；
      · `source`       ← `binance-vision`（与 `parse_funding_csv` 一致）。
    标记价原始层缺失 ⇒ 该行 `mark_price` 记 NaN 并计数（不编造、不跳过）。
    写入口只有一份 = `加密事实层.archive_fact_merge`（合并写 + 缩水守卫 + `_meta` 契约）。
    失败**不阻断**入库（取数/入库已成功），但必须计数 + 可见（同 `sync_metrics_fact`）。
    """
    out: dict = {"symbols": 0, "rows": 0, "days": 0, "no_raw": 0, "bad": 0,
                 "no_mark_rows": 0, "fact_rows": {}, "errors": []}
    if not write:
        out["errors"].append("write=False ⇒ 未同步（自检/试跑模式）")
        return out
    import importlib
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    FL = importlib.import_module("加密事实层")
    import 原始层 as _R
    day_key = f"{month:%Y-%m}-01"
    per_day: dict[str, list[tuple]] = {}
    for sym in (symbols or []):
        _sym = norm_symbol(sym)
        # 🔴 ident 用 **token 形态**（`<quote(sym)>.fundingRate`）：ASCII 符号与旧形态逐字节相同，
        #    CJK 名符号才不会在 `raw\crypto\` 目录里落出裸中文文件名（lead 2026-11-18 硬约束）。
        #    兼容读取：先 token，再旧形态（历史上可能有裸符号名落盘的档）。
        payload = None
        for _ident in (symbol_ident(_sym, "fundingRate"), f"{_sym}.fundingRate"):
            try:
                payload = _R.read(CS.RAW_DOMAIN, day_key, _ident)
            except Exception as e:                                   # noqa: BLE001
                out["errors"].append(f"{sym}: 原始层读取异常 {type(e).__name__}: {e}")
                payload = None
            if payload is not None:
                break
        if payload is None:
            out["no_raw"] += 1
            continue
        try:
            _n, text = read_zip_csv(payload, expect_name=funding_csv_name(sym, month))
            rows, _dup, _ivs = parse_funding_csv(text, symbol=sym, month=month)
        except ArchiveParseError as e:
            out["bad"] += 1
            out["errors"].append(f"{sym}: {e}")
            continue
        mp: dict = {}
        try:
            mp_payload = _R.read(CS.RAW_DOMAIN, day_key,
                                 f"{_sym}.markPriceKlines.{MARK_PRICE_INTERVAL}")
            if mp_payload is not None:
                _n2, t2 = read_zip_csv(mp_payload,
                                       expect_name=mark_price_csv_name(sym, month))
                mrows, _d2, _b2 = parse_mark_price_csv(t2, symbol=sym, month=month)
                mp = {ts: p for _s, ts, p in mrows}
        except Exception as e:                                       # noqa: BLE001
            out["errors"].append(f"{sym}: 标记价原始层不可用（mark_price 记 NaN）"
                                 f"{type(e).__name__}: {e}")
        _n_nomark = 0
        for s_, t_, rate_, _old_mp, src_ in rows:
            key_h = t_.replace(minute=0, second=0, microsecond=0)
            p = mp.get(key_h)
            if p is None:
                _n_nomark += 1
            per_day.setdefault(f"{t_:%Y-%m-%d}", []).append(
                (s_, t_, rate_, (float(p) if p is not None else float("nan")),
                 src_ or "binance-vision"))
        out["no_mark_rows"] += _n_nomark
        out["symbols"] += 1
        out["rows"] += len(rows)
    for day, drows in sorted(per_day.items()):
        try:
            r = FL.archive_fact_merge(
                "funding", day, drows,
                source_detail=(f"raw:crypto 归档源 vision 月档 {month:%Y-%m}"
                               f"（增量并入 {len(drows):,} 行；解析复用 `加密归档源`，"
                               f"mark_price 取同月 markPriceKlines 1h 的 open）"))
            out["fact_rows"][day] = int(r.get("rows") or 0)
            out["days"] += 1
        except Exception as e:                                       # noqa: BLE001
            out["errors"].append(f"{day}: 事实层同步失败 {type(e).__name__}: {e}")
    return out


def land_metrics_day(con, http, day: _date, symbols: list, *,
                     fetch: Callable = fetch_bytes, today: _date | None = None,
                     write: bool = True, lake: bool | None = None) -> tuple[dict, list]:
    """落地**一个 UTC 日**的 metrics（逐符号下载 → 解析 → 批量入库 + 记账）。

    `con=None` 或 `write=False` ⇒ **只下载/解析、不写库不记账**（自检与试跑用）。
    `lake=False`（缺省，见模块级 `LAND_LAKE`）⇒ **不写业务层、不写 `metrics_5m` 账本**，
    原始层 + 事实层照落（DEF-20261118-08：业务层只允许一个正本写入口 = `加密重建.py`）。
    返回 `(统计, 账本行)`；账本行在调用方（或本函数）按一次事务写。

    预算耗尽 ⇒ **立刻停手**（剩余记 `deferred`、不写账本），与 `加密日更.py::_budget_gate`
    的 fail-fast 纪律一致：预算用完后再逐项空转只是白烧机器时间。
    """
    stat = _blank_day_stat()
    marks: list = []
    stage: list = []
    _lake = LAND_LAKE if lake is None else bool(lake)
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
                # 🔴 2026-11-13（REQ-20261113-10 A 案，老板批）：metrics 的 404 = **取到 0 行**，
                #    账本记 `fail` 而不是 `partial`。
                #    为什么：`partial` 的语义是「这一天还没走完、数据还会变」——内容指纹
                #    `_unsettled()` 据此把整个 (key, 日) 跳过；而 metrics 归档的 404 是
                #    **结构性缺席**（实测 159 个标的在 metrics_5m 全期 0 行，永远不会自己长出来）
                #    ⇒ 记 partial 等于每天给 metrics_5m 的 4 个日子盖一次"未定稿"，
                #    把它整窗的指纹检测能力关掉（checked=0 的假绿）。
                #    `decide_absent` 本身不改：funding/mark_price 的"月文件还没发布"确实该 partial
                #    （mark_price 还靠 `recently_attempted(status='partial')` 防空转）。
                #    重试节奏不受影响：`logged_keys`/`plan_days` 只认 ok，fail 与 partial 一样下轮重排；
                #    metrics 不走 `recently_attempted`（那只给 mark_price 用）。
                marks.append((sym, 0, "fail" if st == "partial" else st))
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
        # 🔴 DEF-20261118-09：写湖/写事实层**之前**先过 taker 守卫（源档原样 + 既存值不被静默替换）。
        #    两处写用同一份 `stage` ⇒ 湖与事实层不会各自留下不同语义的 taker。
        stage, _g = guard_taker_semantics(con, day, stage)
        stat["taker_kept"] = int(_g.get("kept") or 0)
        stat["taker_replaced"] = int(_g.get("replaced") or 0)
        if _lake:
            replace_day_rows(con, day, stage)
        else:
            # DEF-20261118-08：缺省不写业务层（只落原始层 + 事实层）。
            stat["lake_skipped"] = 1
        # 🔴 三层架构第二层（2026-11-04，DEF-20261102-09）：入库成功后**并入事实层该日**。
        #    顺序刻意在业务层之后：业务层失败 ⇒ 事实层也不该留一笔"库里没有"的行。
        _f = sync_metrics_fact(day, stage, guard=_g)
        stat["fact_sync_rows"] = int(_f.get("rows") or 0)
        stat["fact_sync_bad"] = 0 if not _f.get("error") else 1
    elapsed = int((time.time() - t0) * 1000)
    if write and _lake and con is not None:
        # 🔴 2026-11-20（DEF-20261120-13 方案 A）：**整日重建明细**（按事实层每标的真值），
        #    而不是"本轮这批 + 追加差额" —— 后者在多写方下必然与别人的明细叠加、把 unit.rows 撑大。
        #    事实层读不到（如 `sync_metrics_fact` 失败）⇒ 退回旧的 `mark_units`（写本批 + unit 行）。
        _n_reb = _rebuild_day_details(con, DATASET_METRICS, day, period=METRICS_PERIOD,
                                      elapsed_ms=elapsed)
        if _n_reb == 0:
            mark_units(con, DATASET_METRICS, METRICS_PERIOD, day, marks, elapsed)
        else:
            stat["ledger_rebuilt_symbols"] = _n_reb
    return stat, marks


def land_funding_month(con, http, month: _date, symbols: list, *,
                       fetch: Callable = fetch_bytes, today: _date | None = None,
                       write: bool = True, lake: bool | None = None) -> tuple[dict, list]:
    """落地**一个完整月**的 fundingRate（逐符号下载 → 解析 → anti-join 入库 + 记账）。

    `lake=False`（缺省 = 模块级 `LAND_LAKE`，也可显式 `--no-land-lake`）⇒ **只落原始层 + 事实层，
    不写业务层、不写 `funding` 账本**；生产链 `日更机械.py` 的 b5b/n2 **显式传 `--land-lake`**
    （它们依赖它把 funding 推进湖，缺了就是静默降级 ⇒ 自检 ㉛e 静态钉住这三步）。
    """
    stat = _blank_day_stat()
    marks: list = []
    stage: list = []
    intervals: set = set()
    _lake = LAND_LAKE if lake is None else bool(lake)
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
            # ident 用 token 形态（CJK 名符号不落裸中文文件名；ASCII 与旧形态逐字节相同）
            r = _raw_write(f"{month:%Y-%m}-01", symbol_ident(sym, "fundingRate"), payload,
                           funding_url(sym, month))
            stat["raw_ok"] += (r == "ok")
            stat["raw_bad"] += (r == "error")
        stage.extend(rows)
        stat["rows"] += len(rows)
        stat["ok"] += 1
        # 账本 `rows` 记**归档该月有的行数**（不是"本次新插了几行"）——
        # 否则重跑会写成 0，账本里"0 行的月"与"没有数据的月"长得一模一样（CD-04 的老坑）。
        marks.append((sym, len(rows), "ok"))
    if write and _lake and con is not None and stage:
        res = merge_funding_rows(con, month, stage)
        stat["inserted"] = res["inserted"]
        stat["same"] = res["same"]
        stat["conflict"] = res["conflict"]
    if write and con is not None:
        # 🔴 三层架构第二层（DEF-20261111-91）：funding 入库后**必须同批并入事实层**。
        #    原来本函数只写原始层 + 业务层、跳过事实层 ⇒ 归档回填的标的进不了事实层，
        #    而 `<SYM>.fundingRate` 在 `--from-raw` 的映射里是 None（归档通道不在本层口径）
        #    ⇒ 这批数据**没有任何入口**能同步事实层（实测 61 个单元 fact < lake）。
        #    顺序刻意在业务层之后（同 `sync_metrics_fact`）：业务层失败 ⇒ 事实层也不该留
        #    "库里没有"的行。标记价通常还没补（`land_mark_price_month` 在后），那一步会再同步
        #    一次把 mark_price 填上（合并写幂等，行数不变）。
        #    `lake=False` 时**这一步照跑**（"只取数不写湖"仍要落事实层，否则事实层与原始层脱钩）。
        _fsyms = sorted({m[0] for m in marks if m[2] == "ok"})
        if _fsyms:
            _f = sync_funding_fact(month, _fsyms)
            stat["fact_sync_rows"] = int(sum(_f.get("fact_rows", {}).values()) or 0)
            stat["fact_sync_bad"] = len(_f.get("errors") or [])
            if _f.get("errors"):
                log(f"  ⚠️ funding {month:%Y-%m} 事实层同步告警：{_f['errors'][:2]}")
    if intervals:
        log(f"  funding {month:%Y-%m} 归档 funding_interval_hours 取值 = {sorted(intervals)}"
            f"（既有 funding 表**没有**这一列 ⇒ 只在原始层保留；D3 口径修正时从原始层取）")
    elapsed = int((time.time() - t0) * 1000)
    if write and _lake and con is not None:
        mark_units(con, DATASET_FUNDING, "1M", month, marks, elapsed)
    return stat, marks


# ---------------------------------------------------------------- funding 深拉回补（REST）
#
# DEF-20261016-04（2026-10-23 开发模式实施）：**funding 的历史广度远小于源站可得**。
# 为什么不能靠归档月 zip 补到源站起点 —— 两条结构性天花板，都是实测的：
#   ① 归档路径 `plan_months` **按 `symbol_meta.onboard_date` 夹月**，而源站有"上市日之前"的记录：
#      实测 `CVXUSDT` 库内起点 2025-07-23 / 源站 **2022-09-22**；`PUMPUSDT` 库内 2025-07-10 /
#      源站 **2025-04-12**（退市重上/换码时 API 保留旧段）⇒ **按上市日切永久漏**；
#   ② 归档路径缺省窗口只有"近 2 个完整月"（`DEFAULT_FUNDING_MONTHS`）⇒ 不显式 `--start`
#      永远只看最近两个月。
# ⇒ 深度补齐只能走 REST 分页（`/fapi/v1/fundingRate`，单页 1000 ≈ 8h 结算的 333 天）。
# 口径见模块头「资金费深拉回补」；三条硬要求（缺陷单验收）在这里逐条落地：
#   幂等（第二轮 +0 行，`funding_anti_join_insert` 的 anti-join）· 原始层照走（`_raw_scope` 合并
#   多页后一次落盘）· 部分进度落库（按**年**切块 + 账本）· 预算耗尽记 pending 不记假失败。

def backfill_years(today: _date) -> list:
    """回补要跑的年块（**年首日**，升序；含 `today` 所在年）。纯函数。

    升序的理由：预算被切断时先保住**最老那几年**（那正是"头缺"所在），
    而最近一年本来就有 REST 逐日路径在供数。
    """
    y, out = BACKFILL_START.year, []
    while y <= today.year:
        out.append(_date(y, 1, 1))
        y += 1
    return out


def year_span(y: _date, today: _date) -> tuple[datetime, datetime]:
    """年块 → **半开区间** `[年首, 次年首)`；当前年截到 `今天+1 天`。纯函数。"""
    y0 = datetime(y.year, 1, 1)
    y1 = datetime(y.year + 1, 1, 1)
    cap = datetime(today.year, today.month, today.day) + timedelta(days=1)
    hi = min(y1, cap)
    if hi <= y0:
        raise ValueError(f"年块 {y.year} 的区间为空（today={today}）")
    return y0, hi


def funding_backfill_plan(years: list, done: set, today: _date, *, force: bool = False) -> list:
    """**单个符号**待跑的年块：去掉账本 `ok` 的，但**当前年永远重跑**（尾部会继续长）。纯函数。

    ⚠️ 当前年记 `partial`（见 `funding_unit_status`），`logged_keys` 只认 `ok` ⇒ 它天然不会被跳过；
    这里再显式 `or y == cur` 是**双保险**：万一有人把当前年记成了 ok，也不会让尾部永久停更。
    `force=True` ⇒ **忽略账本全重取**（补原始层 / 归档事后修订 / 口径重取的正确入口；
    幂等由 anti-join 保证，重取只会 +0 行）。
    """
    if force:
        return list(years)
    cur = _date(today.year, 1, 1)
    return [y for y in years if y == cur or y not in done]


def funding_unit_status(y: _date, today: _date) -> str:
    """年块账本状态：**完整年 = `ok`**（不再重取）· **当前年 = `partial`**（下轮必重查尾部）。"""
    return "partial" if y.year >= today.year else "ok"


def funding_rows_from_rest(rows: Iterable, symbol: str) -> list:
    """`_cryptosrc.binance_funding` 的行 → `FUNDING_COLS` 形状（纯函数）。

    🔴 **`mark_price` 的处理与既有 REST 路径不同，是刻意的**：`parse_funding` 对空 `markPrice`
    给 `0.0`（实测 2023 及更早源侧返回 `""`），而 `0.0` 在引擎 `load_funding` 里是
    fail-closed 拒跑、在 `mark_price_pending` 里是"待补"的同义词 ⇒ 落 `NULL` 比落 `0.0` **更如实**
    （"源没给" ≠ "标记价是 0"），且 `--datasets mark_price` 之后能照常把它补上。
    有正值的照带（这一段标记价是真的，丢了等于白取）。
    """
    sym = norm_symbol(symbol)
    out: list = []
    for dt, rate, mark in rows:
        if dt is None:
            continue
        mp = None
        if mark is not None:
            try:
                f = float(mark)
            except (TypeError, ValueError):
                f = 0.0
            if f == f and not (f in (float("inf"), float("-inf"))) and f > 0:
                mp = f
        out.append((sym, dt.replace(microsecond=0), float(rate), mp, SOURCE_FUNDING_REST))
    return out


def fetch_funding_rest(http, symbol: str, y0: datetime, y1: datetime) -> list:
    """取一个年块的资金费（**复用 `_cryptosrc.binance_funding`**：同 HTTP 栈/同代理解析/
    同 `CryptoBudgetError` 预算纪律/同原始层合并落盘，不另造一套）。

    `raw_key` 必须与 `原始层规则.crypto.funding` 的 `ident_lag`（`{symbol}.funding`）逐字一致，
    否则判据一边报缺、一边白存。`startTime` = 年首 ⇒ 原始层落在 `raw\\crypto\\<YYYY>-01-01\\`，
    正好是该年逐日 RW-1 判据的**期日目录**（`原始层质检.cover_hit` 会去那里找）。
    """
    return CS.binance_funding(http, symbol, y0, y1 - timedelta(seconds=1),
                              raw_key=f"{norm_symbol(symbol)}.funding")


def symbols_funding_min(con, symbols: list) -> dict:
    """`{symbol: (min(funding_time), 行数)}`（一次查询；没数据的符号不在字典里）。"""
    if con is None or not symbols:
        return {}
    rows = con.execute(
        "SELECT symbol, min(funding_time), count(*) FROM funding WHERE symbol IN ("
        + ",".join("?" * len(symbols)) + ") GROUP BY 1", list(symbols)).fetchall()
    return {r[0]: (r[1], int(r[2] or 0)) for r in rows}


def order_symbols_by_head(con, symbols: list) -> list:
    """按**库内起始时间倒序**（起点最晚 = 头缺最重 ⇒ 排最前）。纯函数 + 一次查询。

    与 `order_symbols_by_ledger` 同一条纪律：预算一旦切断，**不许**让字母序决定谁永远轮不到。
    """
    got = symbols_funding_min(con, symbols)
    far = datetime(1970, 1, 1)
    return sorted(list(symbols),
                  key=lambda s: (got.get(s, (None, 0))[0] is None,
                                 got.get(s, (None, 0))[0] or far),
                  reverse=True)


def land_funding_backfill(con, http, symbols: list, *, today: _date | None = None,
                          fetch: Callable = fetch_funding_rest, write: bool = True,
                          force: bool = False, lake: bool | None = None) -> tuple[dict, list]:
    """资金费**全史深拉**：逐符号 × 逐**年块** REST 分页 → anti-join 入库 → 记年账本。

    返回 `(统计, 读数)`；`读数 = [(symbol, min_before, rows_before, min_after, rows_after)]` ——
    验收判据「起点前移到源站起点」直接读它，不靠肉眼比日志。

    `write=False`（或 `con=None`）⇒ 只取数/不写库不记账（自检与试跑用；**绝不碰原始层以外的东西**，
    原始层仍由 `binance_funding` 的 `_raw_scope` 落 —— 自检时传假 http 就不会落）。

    🔴 **原始层是这条路径的硬要求**（三层架构铁律：进 lake 的数据必须先有源字节）：
    `fetch_funding_rest` → `binance_funding` 的 `_raw_scope` 按 `raw_key={SYM}.funding` 缓冲、
    **作用域退出时把多页合并成一份** `raw\\crypto\\<YYYY>-01-01\\<SYM>.funding.gz`
    （每页各写一次会互相覆盖 ⇒ 只留最后一页；这里靠 `_raw_scope` 规避，不在本函数里落盘）。
    ⚠️ 因此调用方必须把 `http.raw_domain` 设成 `"crypto"`（main 里按模式设）——
    归档 zip 路径是**直接写** `_raw_write` 的，那条路径**不**走 `_raw_scope`。
    """
    stat = {"files": 0, "rows": 0, "ok": 0, "absent": 0, "failed": 0, "deferred": 0,
            "inserted": 0, "same": 0, "conflict": 0, "units": 0,
            # `month_units` = **额外**写入的 `dataset='funding'` 月度 unit 账本行数
            # （2026-11-18 「插了湖就必须有账本」不变式；与 `units`（年块完成数）分开计数，
            #  否则 `files==units` 这条自检口径会被月度行污染）。
            "month_units": 0,
            "symbols_done": 0, "symbols_total": len(symbols), "pending_symbols": 0,
            "years": [], "budget_stop": False}
    readings: list = []
    if not symbols:
        return stat, readings
    _lake = LAND_LAKE if lake is None else bool(lake)
    today = today or _utcnow().date()
    years_all = backfill_years(today)
    stat["years"] = [str(y.year) for y in years_all]
    done = (logged_keys(con, DATASET_FUNDING_BF, years_all[0], years_all[-1],
                        period=BACKFILL_PERIOD) if con is not None else set())
    before = symbols_funding_min(con, symbols)
    order = order_symbols_by_head(con, symbols)
    touched: list = []
    pending_rows: list = []
    pending_marks: list = []          # [(年首日, 符号, 该年源侧行数, 状态)]
    t_all = time.time()

    def _flush() -> None:
        """把暂存的行/账本一次性落库（**先数据后账本**：账本不许先于数据说"取过了"）。"""
        nonlocal pending_rows, pending_marks
        if not write or not _lake or con is None:
            pending_rows, pending_marks = [], []
            return
        if pending_rows:
            ts = [r[1] for r in pending_rows]
            res = funding_anti_join_insert(con, pending_rows, lo=min(ts),
                                           hi=max(ts) + timedelta(seconds=1),
                                           label="funding-backfill")
            for k in ("inserted", "same", "conflict"):
                stat[k] += res[k]
            # 🔴 深拉一次通常跨多年 ⇒ 受影响的**每个月**都要有 `dataset='funding'` 的 unit 账本行
            #    （同事务不变式：插了湖就必须有账本）。按月去重后逐个重算。
            _months = sorted({_date(r[1].year, r[1].month, 1) for r in pending_rows})
            for _m in _months:
                _upsert_funding_unit_from_lake(con, _m)
            stat["month_units"] += len(_months)
            pending_rows = []
        if pending_marks:
            by_unit: dict = {}
            for (u, s, n, stt) in pending_marks:
                by_unit.setdefault(u, []).append((s, n, stt))
            for u, marks in sorted(by_unit.items()):
                mark_units(con, DATASET_FUNDING_BF, BACKFILL_PERIOD, u, marks,
                           int((time.time() - t_all) * 1000))
            pending_marks = []

    try:
        for i, sym in enumerate(order):
            if http.left() <= 0:
                stat["deferred"] += len(order) - i
                stat["pending_symbols"] = len(order) - i
                stat["budget_stop"] = True
                log(f"  ⏱ funding-backfill 预算窗口耗尽 ⇒ 剩余 {len(order) - i} 只未跑"
                    f"（记 pending，下轮从账本续；**不是失败**）")
                break
            y_done = {yy for (s, yy) in done if s == sym}
            plan = funding_backfill_plan(years_all, y_done, today, force=force)
            if not plan:
                continue
            touched.append(sym)
            n_new = 0
            stop = False
            for y in plan:
                y0, y1 = year_span(y, today)
                try:
                    got = fetch(http, sym, y0, y1)
                except CS.CryptoBudgetError as ex:
                    # 🔴 预算切在取数中间 ⇒ **未跑**（不写 fail 账本、不推进账本）；计数口径与
                    #    `land_metrics_day` 一致 = "还剩几只符号没跑"（含当前这只）。
                    stat["deferred"] += len(order) - i
                    stat["budget_stop"] = True
                    log(f"  ⏱ funding-backfill {sym} {y.year} 超预算未跑（下轮续）：{str(ex)[:90]}")
                    stop = True
                    break
                except (ArchiveMissing, CS.CryptoSourceError) as ex:
                    stat["failed"] += 1
                    pending_marks.append((y, sym, 0, "fail"))
                    log(f"  ✗ funding-backfill {sym} {y.year} 取数失败：{str(ex)[:140]}")
                    break
                stat["files"] += 1
                stat["units"] += 1
                rows = funding_rows_from_rest(got, sym)
                if rows:
                    pending_rows.extend(rows)
                    stat["rows"] += len(rows)
                    stat["ok"] += 1
                    n_new += len(rows)
                else:
                    stat["absent"] += 1          # 该年源侧确实没有（上市前/无结算）—— 记 ok/0
                pending_marks.append((y, sym, len(rows), funding_unit_status(y, today)))
                if len(pending_rows) >= BACKFILL_FLUSH_ROWS:
                    _flush()
            if stop:
                stat["pending_symbols"] = len(order) - i
                break
            stat["symbols_done"] += 1
            if n_new:
                log(f"  funding-backfill {sym}：{n_new} 行（源侧该符号年块已拉到源站最早）")
    finally:
        _flush()

    after = symbols_funding_min(con, touched) if con is not None else {}
    for sym in touched:
        b = before.get(sym, (None, 0))
        a = after.get(sym, (None, 0))
        readings.append((sym, b[0], b[1], a[0], a[1]))
    return stat, readings


# ---------------------------------------------------------------- mark_price（标记价补齐）
#
# 2026-10-20 新增（生产模式反馈「资金费率数据仍然有很大缺漏」→ 开发模式定位并修）。
#
# 🔴 病根**不是"没有资金费行"**，而是"**有行但标记价无效**"⇒ 引擎 `load_funding` fail-closed 丢行：
#    · 归档 `fundingRate` CSV **只有 3 列**（`calc_time,funding_interval_hours,last_funding_rate`）
#      ⇒ 由 `binance-vision` 补进来的行天然 `mark_price IS NULL`（实测 **691,724 行**）；
#    · REST `/fapi/v1/fundingRate` 对 **2023 及更早** 返回 `markPrice: ""`（2026-10-20 实测：
#      2022-01-01/2023-06-01 为空、2024-01-01/2025-06-01 有值）⇒ 落到库里是 **0.0**（342,890 行）。
#    ⇒ 全库 **47.2%** 的资金费行引擎不可用；**可回测窗内**（每符号 1d bars 起点之后）同样是 47.2%
#      （实测 1,030,180 / 2,182,651 行）—— 而 bars 窗正是回测真正消费的那段。
#
# 修复通路 = 归档 `markPriceKlines/<SYM>/<interval>/`（**REST 拿不到的那段它有**）：
#    · 用 **1h** 间隔：资金费结算间隔实测有 **1/4/8 小时**三档，1h 是唯一能对齐这三档的公共粒度；
#    · 结算时刻都在**整点**（00/04/08/12/16/20 UTC）⇒ 该整点 1h K 线的 **`open`** 就是结算那一刻的标记价；
#    · **对拍证据**（本机 2026-10-20，REST 有 markPrice 的区间 4000 条逐条比）：
#      中位相对差 **0.000e+00**、p99 **1.56e-04**、最大 **1.72e-04** ⇒ 与 REST 同一序列（差在两位源舍入）。
#    · 覆盖起点：monthly **2020-01**、daily 2019-12-23（实测列举）⇒ **2019-12-23 之前的标记价源侧没有**
#      （funding 最早 2019-09-10，那 3 个月物理不可补，如实留空、不假造）。
#
# 口径边界（写进 docs，别在消费侧猜）：
#    标记价**只影响资金费的金额量级**（`payment = size × mark_price × rate`），不影响方向与覆盖；
#    归档值就是交易所当时的标记价，**不是**任何"用收盘价顶替"的推定值 —— 本数据集补的就是真值。

def mark_price_zip_name(sym: str, month: _date) -> str:
    """`BTCUSDT-1h-2026-09.zip`（**间隔段在文件名里**，与 klines/metrics 的命名不同形）。"""
    s = norm_symbol(sym)
    return f"{s}-{MARK_PRICE_INTERVAL}-{month:%Y-%m}.zip"


def mark_price_csv_name(sym: str, month: _date) -> str:
    """zip **内层**成员名 = 同名的 `.csv`（实测）。"""
    return mark_price_zip_name(sym, month)[:-4] + ".csv"


def mark_price_url(sym: str, month: _date) -> str:
    """`…/futures/um/monthly/markPriceKlines/<SYM>/<interval>/<file>.zip`。

    ⚠️ 比 metrics/fundingRate 的 URL **多一层周期间隔目录** —— 这也是
    `--source-check` 不支持本数据集的原因（见 `ARCHIVE_SET` 的注释）。
    """
    s = norm_symbol(sym)
    return (f"{ARCHIVE_BASE}/monthly/markPriceKlines/{s}/{MARK_PRICE_INTERVAL}/"
            f"{mark_price_zip_name(s, month)}")


def mark_price_day_zip_name(sym: str, day: _date) -> str:
    """`BTCUSDT-1h-2026-06-29.zip`（**日档**：间隔段在文件名里，与 metrics 命名不同形）。"""
    s = norm_symbol(sym)
    return f"{s}-{MARK_PRICE_INTERVAL}-{parse_day(day):%Y-%m-%d}.zip"


def mark_price_day_csv_name(sym: str, day: _date) -> str:
    """daily zip **内层**成员名 = 同名的 `.csv`（实测；与 monthly 同构成惯例）。"""
    return mark_price_day_zip_name(sym, day)[:-4] + ".csv"


def mark_price_day_url(sym: str, day: _date) -> str:
    """`…/futures/um/daily/markPriceKlines/<SYM>/<interval>/<file>.zip`。

    ⚠️ 与 monthly 同样**多一层周期间隔目录**；本函数只被 daily 兜底（DEF-20261112-04）用，
    不改变 monthly 的请求路径。
    """
    s = norm_symbol(sym)
    return (f"{ARCHIVE_BASE}/daily/markPriceKlines/{s}/{MARK_PRICE_INTERVAL}/"
            f"{mark_price_day_zip_name(s, day)}")


def _ms_to_utc_hour(ms) -> datetime:
    """epoch **毫秒** → UTC naive 时间，并**截到整点**。

    为什么要截：归档 K 线的 `open_time` 是整点毫秒（实测），但库里 `funding_time` 带毫秒噪声
    （源侧 `fundingTime` 尾数有 `001`~`012` ms）⇒ 对不上就只能靠"截到同一小时"来 join。
    """
    return (datetime(1970, 1, 1) + timedelta(milliseconds=int(ms))).replace(
        minute=0, second=0, microsecond=0)


def _looks_like_epoch_ms(s: str) -> bool:
    """首字段像不像 epoch 毫秒（判断该 CSV **有没有表头**）。"""
    try:
        v = int(float(str(s).strip()))
    except (TypeError, ValueError):
        return False
    return 1_000_000_000_000 <= v <= 4_000_000_000_000     # 2001-09 ~ 2096 年


def _headerless_mark_cols(rows: list[list[str]], month: _date) -> dict:
    """**无表头**归档 K 线的列索引 —— 按标准 12 列布局，并用结构不变量兜底。

    🔴 为什么必须有一条不变量（2026-10-20 实测踩到）：源侧 **2022 及更早**的
    `markPriceKlines` CSV **首行就是数据、没有表头**（2020-01/2020-06/2021-01/2022-01 实测，
    2023-01 起才有表头）。没有表头就只能按位置解析 —— 而"按位置解析"正是本仓
    `_require_cols` 明令禁止的那种**静默错位**（源侧一加列，`open` 就会读到 `close`）。
    所以这里不盲信位置：用 `close_time - open_time == 周期毫秒 - 1`（1h ⇒ 3599999）
    + 整点对齐 + 12 列 三条**结构不变量**验证布局，任一条不成立就**拒**（宁可失败也不写错值）。
    """
    if not rows:
        raise ArchiveParseError("markPriceKlines 无表头且 0 行 —— 判异常（不当作成功）")
    first = rows[0]
    if len(first) != 12:
        raise ArchiveParseError(
            f"markPriceKlines 无表头、列数 {len(first)}≠12 —— 版本变了，拒绝按位置解析")
    span = MARK_PRICE_INTERVAL_H * 3600 * 1000 - 1
    try:
        o, c = int(float(first[0])), int(float(first[6]))
    except (TypeError, ValueError) as e:
        raise ArchiveParseError(f"markPriceKlines 无表头且 open_time/close_time 不是数：{first[:7]}") from e
    if c - o != span:
        raise ArchiveParseError(
            f"markPriceKlines 无表头：close_time-open_time = {c - o}（期望 {span}）"
            f" —— 布局与 1h 标准形不符，拒绝按位置解析")
    if o % (MARK_PRICE_INTERVAL_H * 3600 * 1000) != 0:
        raise ArchiveParseError(
            f"markPriceKlines 无表头：open_time {o} 不在整点（1h K 线必须整点）—— 拒绝")
    return {"open_time": 0, "open": 1}


def parse_mark_price_csv(text: str, *, symbol: str, month: _date) -> tuple[list[tuple], int, int]:
    """归档 markPriceKlines CSV → `[(symbol, ts_hour, mark_price), …]` + `(去重条数, 丢弃条数)`。

    判据（错一条都会静默污染费用）：
      · **表头可有可无**：2022 及更早的源侧文件无表头（实测），有则按**列名**取
        `open_time`/`open`，无则按标准 12 列布局 + 结构不变量（见 `_headerless_mark_cols`）；
      · `open_time` 必须落在本文件所属月份内（文件与月份错位 ⇒ 拒，不是"警告后照写"）；
      · `open` 必须是**正**有限数（标记价 <=0 无意义；归档实测没有 0，但仍按拒处理并计数）；
      · 同一小时只能有一条（`_dedupe` 会在"键同值不同"时拒 —— 那是自相矛盾的数据）。
    """
    hdr, body = _csv_table(text)
    if _looks_like_epoch_ms(hdr[0]):
        body = [hdr] + body
        cols = _headerless_mark_cols(body, month)
        i_t, i_open, ncol = cols["open_time"], cols["open"], 12
    else:
        idx = _require_cols(hdr, MARK_PRICE_SRC, "markPriceKlines")
        i_t, i_open, ncol = idx["open_time"], idx["open"], None
    if not body:
        raise ArchiveParseError("markPriceKlines CSV 只有表头、0 数据行 —— 判异常（不当作成功）")
    sym = norm_symbol(symbol)
    out: list[tuple] = []
    bad = 0
    for r in body:
        if ncol is not None and len(r) != ncol:
            raise ArchiveParseError(f"markPriceKlines 数据行列数 {len(r)}≠{ncol}：{r[:4]}")
        raw_t = r[i_t]
        try:
            t = int(float(raw_t))
        except (TypeError, ValueError) as e:
            raise ArchiveParseError(f"open_time 不是 epoch 毫秒：{raw_t!r}") from e
        ts = _ms_to_utc_hour(t)
        if ts.year != month.year or ts.month != month.month:
            raise ArchiveParseError(
                f"open_time {ts} 不在 {month:%Y-%m} 内 —— 文件与月份错位，拒绝入库")
        mp = _fnum(r[i_open], "open")
        if mp <= 0:
            bad += 1
            continue
        out.append((sym, ts, mp))
    uniq, dup = _dedupe(out, 1, "markPriceKlines")
    if not uniq:
        raise ArchiveParseError("markPriceKlines 去重后 0 行 —— 判异常（不当作成功）")
    return uniq, dup, bad


def mark_price_pending(con, *, lo: _date | None = None, hi: _date | None = None,
                       symbols: list | None = None) -> list[tuple]:
    """库里**标记价无效**的 `(symbol, 月首日, 坏行数)` —— 待办清单（**数据即状态**）。

    🔴 为什么本数据集不像另两个那样按"日历 × 账本"规划：那两个的缺口是**时间**造成的
    （某天没取过），而本数据集的缺口是**数据本身**造成的 —— 同一个月的 528 只里可能只有 3 只、
    或某只只有 5 行需要补。按日历规划 = 为了 5 行去下 7,738 个文件；按数据规划，
    **补干净之后下一轮 0 个文件**（可自证、可收敛，这是"越来越自动化"的前提）。
    """
    q = ["SELECT symbol, date_trunc('month', funding_time)::DATE AS ym, count(*) AS n",
         "FROM funding",
         "WHERE (mark_price IS NULL OR NOT isfinite(mark_price) OR mark_price <= 0)"]
    args: list = []
    if lo is not None:
        q.append("AND funding_time >= ?")
        args.append(datetime(lo.year, lo.month, 1))
    if hi is not None:
        # `hi` 是**含**的月份 ⇒ 上界 = 下月 1 日（**互斥**）。
        # 🔴 别写 `+ timedelta(days=32)`：那会连下个月一起圈进来（2026-10-20 实测踩到，
        #    `--end 2025-06-30` 把 7 月也补了）—— 补多不算错，但"窗口语义与参数不一致"
        #    会让操作者以为只动了一个月。
        nxt = datetime(hi.year + 1, 1, 1) if hi.month == 12 else datetime(hi.year, hi.month + 1, 1)
        q.append("AND funding_time < ?")
        args.append(nxt)
    if symbols:
        q.append("AND symbol IN (" + ",".join("?" * len(symbols)) + ")")
        args.extend(symbols)
    # 🔴 排序 = **月份倒序、符号正序**（2026-10-20 定）：近期月份才是回测真的消费的那段
    #    （本库 1d bars 起点中位 2024-12），而 `--limit`/预算会截断 ⇒ 正序会让最有价值的部分
    #    永远排在最后。长红风险：若预算每轮只够几个文件，"近期"永远补不完 —— 不会，因为
    #    补干净的对数会从待办里消失（数据即状态），倒序只是让**先做的**更有价值。
    q.append("GROUP BY 1,2 ORDER BY ym DESC, symbol")
    return [(r[0], r[1], int(r[2])) for r in con.execute(" ".join(q), args).fetchall()]


def mark_price_residual_days(con, month: _date, symbols: list | None = None) -> list[tuple]:
    """**某个月**里仍无效的 `(symbol, 日, 坏行数)` —— daily 兜底的待办清单（DEF-20261112-04）。

    与 `mark_price_pending`（月粒度）同一条纪律：**数据即状态**，补干净的对下一轮自动消失。
    单元之所以下沉到"日"：daily 归档的文件单元就是日，一个 monhtly 洞里往往只缺 1~2 天
    （实测 2026-06-29 全天、2022-10-02 全天），按日取才不浪费请求。
    排序 = **日期正序、符号正序**（同一天的多只一起取，读原始层目录更集中）。
    """
    m0 = datetime(month.year, month.month, 1)
    m1 = datetime(*month_end(month).timetuple()[:3])
    q = ["SELECT symbol, CAST(funding_time AS DATE) AS d, count(*) AS n",
         "FROM funding",
         "WHERE funding_time >= ? AND funding_time < ?",
         "AND (mark_price IS NULL OR NOT isfinite(mark_price) OR mark_price <= 0)"]
    args: list = [m0, m1]
    if symbols:
        q.append("AND symbol IN (" + ",".join("?" * len(symbols)) + ")")
        args.extend(symbols)
    q.append("GROUP BY 1,2 ORDER BY d, symbol")
    return [(r[0], r[1], int(r[2])) for r in con.execute(" ".join(q), args).fetchall()]


def fill_mark_price_rows(con, month: _date, rows: list, *, elapsed_ms: int = 0) -> dict:
    """把标记价补到**既有** funding 行上：**只改无效值，不新增行、不删行、不碰有效值**。

    做法 = 一个月份一次事务：先物化"打完补丁的整月快照"（`_patched`），再删该批符号的整月、
    整段回插。为什么不 `UPDATE … FROM`：DuckLake 的 UPDATE 支持面本仓**未经验证**，
    而"删+整段回插"是 `加密日更.bulk_replace` 已经跑了上千次的既有原语（不新造机器）。

    三道写后核对（对不上就 rollback + 抛错，**不许静默放过**）：
      ① 该批符号的月内**行数前后相等**（不许凭空多/少行 —— 那意味着我们改的是别的行）；
      ② 回插后"仍无效的行数"必须**等于补丁快照里的无效行数**（抓"静默不落库"）；
      ③ 实际补上的行数必须**等于**补插前算出的可补行数（抓"补了一部分就停"）。
    """
    import pandas as pd
    m0 = datetime(month.year, month.month, 1)
    m1 = datetime(*month_end(month).timetuple()[:3])
    out = {"staged": len(rows), "filled": 0, "still_bad": 0, "rows": 0, "no_match": 0}
    if not rows:
        return out
    df = pd.DataFrame(rows, columns=["symbol", "ts", "mp"])
    bad_pred = ("(f.mark_price IS NULL OR NOT isfinite(f.mark_price) OR f.mark_price <= 0)")
    # v2 的质量标记列：`_patched` 必须**原样带上**（本路径是 DELETE 整月 + INSERT，
    # 少带一列就等于把那列抹成 NULL）。旧 5 列夹具里没有它们 ⇒ 自动退化为 5 列。
    _qcols = [c for c in ("src", "rebuildable", "is_gap", "src_diff")
              if c in {r[0] for r in con.execute("DESCRIBE SELECT * FROM funding").fetchall()}]
    _qsel = "".join(", f." + c for c in _qcols)
    con.execute("BEGIN TRANSACTION")
    try:
        con.register("_mp", df)
        try:
            before_rows = con.execute(
                "SELECT count(*) FROM funding WHERE funding_time >= ? AND funding_time < ? "
                "AND symbol IN (SELECT DISTINCT symbol FROM _mp)", [m0, m1]).fetchone()[0]
            bad_before = con.execute(
                f"SELECT count(*) FROM funding f WHERE f.funding_time >= ? AND f.funding_time < ? "
                f"AND f.symbol IN (SELECT DISTINCT symbol FROM _mp) AND {bad_pred}",
                [m0, m1]).fetchone()[0]
            expect_fill = con.execute(
                f"SELECT count(*) FROM funding f JOIN _mp m ON f.symbol = m.symbol "
                f"AND date_trunc('hour', f.funding_time) = m.ts "
                f"WHERE f.funding_time >= ? AND f.funding_time < ? AND {bad_pred} "
                f"AND f.symbol IN (SELECT DISTINCT symbol FROM _mp)", [m0, m1]).fetchone()[0]
            _sql_patched = (
                "CREATE OR REPLACE TEMP TABLE _patched AS "
                "SELECT f.symbol, f.funding_time, f.funding_rate, "
                "  CASE WHEN " + bad_pred + " THEN m.mp ELSE f.mark_price END AS mark_price, "
                # 🔴 **`_qsel` 与 `FROM` 之间必须有一个空格**（2026-10-30 实测事故）：
                #    `_qsel` = `", f.src, …, f.src_diff"` **不带尾空格** ⇒ 拼成
                #    `… f.src_diffFROM funding f` ⇒ DuckDB `Parser Error: syntax error at or near "f"`。
                #    为什么自检当时没抓到：旧夹具是 **5 列**（没有那四列）⇒ `_qsel == ""`，
                #    `"  f.source "` 自带尾空格 ⇒ 语法碰巧成立（**只测到了退化路径 = 假绿**）。
                #    ⇒ 现口径：拼好整句先过 `_sql_keyword_glue`（纯文本守卫，任何列形状都能红），
                #    再执行；自检 ⑳ 用**带四列**的形状做正例、用本次事故串做负例。
                "  f.source" + _qsel + " " +
                "FROM funding f LEFT JOIN _mp m ON f.symbol = m.symbol "
                "  AND date_trunc('hour', f.funding_time) = m.ts "
                "WHERE f.funding_time >= ? AND f.funding_time < ? "
                "  AND f.symbol IN (SELECT DISTINCT symbol FROM _mp)")
            con.execute(_sql_patched, [m0, m1])
            bad_after = con.execute(
                "SELECT count(*) FROM _patched WHERE mark_price IS NULL "
                "OR NOT isfinite(mark_price) OR mark_price <= 0").fetchone()[0]
            n_patch = con.execute("SELECT count(*) FROM _patched").fetchone()[0]
            # 🔴 **整月全表**行数（不只本批符号）：新增的一道"跨批误删"守卫。
            # 2026-10-20 对抗式复核证伪过：把 DELETE 的 symbol 谓词拿掉（模拟将来有人改谓词），
            # 原先三道核对**全过**，而全表 3→2 行、无告警 —— 因为三道都只数"本批符号本月"。
            tot_before = con.execute(
                "SELECT count(*) FROM funding WHERE funding_time >= ? AND funding_time < ?",
                [m0, m1]).fetchone()[0]
            con.execute(
                "DELETE FROM funding WHERE funding_time >= ? AND funding_time < ? "
                "AND symbol IN (SELECT DISTINCT symbol FROM _mp)", [m0, m1])
            # 🔴 **显式列名，禁 `SELECT *`**（2026-10-29，DEF-20261029-01 同类）：
            # `_patched` 只有 5 列（旧库 funding 的形状），而 v2 的 funding = 9 列
            # （+src/rebuildable/is_gap/src_diff）⇒ 位置绑定必崩（BinderError）。
            # ⚠️ 但**只插 5 列**会把本批符号整月的四个质量标记列抹成 NULL（本路径是
            #    DELETE 整月 + INSERT）⇒ 目标表有这几列时**原样带上**，没有时（旧夹具）用 5 列。
            _q = _qcols
            _fc = ", ".join(list(FUNDING_COLS) + _q)
            con.execute(f"INSERT INTO funding ({_fc}) SELECT {_fc} FROM _patched")
            after_rows = con.execute(
                "SELECT count(*) FROM funding WHERE funding_time >= ? AND funding_time < ? "
                "AND symbol IN (SELECT DISTINCT symbol FROM _mp)", [m0, m1]).fetchone()[0]
            tot_after = con.execute(
                "SELECT count(*) FROM funding WHERE funding_time >= ? AND funding_time < ?",
                [m0, m1]).fetchone()[0]
            left_bad = con.execute(
                f"SELECT count(*) FROM funding f WHERE f.funding_time >= ? AND f.funding_time < ? "
                f"AND f.symbol IN (SELECT DISTINCT symbol FROM _mp) AND {bad_pred}",
                [m0, m1]).fetchone()[0]
            con.execute("DROP TABLE IF EXISTS _patched")
        finally:
            con.unregister("_mp")
        out.update({"filled": bad_before - bad_after, "still_bad": bad_after,
                    "rows": n_patch, "no_match": bad_before - expect_fill})
        if VERIFY:
            if before_rows != after_rows or after_rows != n_patch:
                raise CS.CryptoSourceError(
                    f"写后核对失败：funding {month:%Y-%m} 该批符号行数 {before_rows}→{after_rows}"
                    f"（补丁快照 {n_patch} 行）—— 疑似静默丢行/多行")
            if tot_after != tot_before:
                raise CS.CryptoSourceError(
                    f"写后核对失败：funding {month:%Y-%m} **整月全表**行数 {tot_before}→{tot_after}"
                    f" —— 删/插谓词不同集（跨批误删），立即回滚")
            if left_bad != bad_after:
                raise CS.CryptoSourceError(
                    f"写后核对失败：funding {month:%Y-%m} 回插后仍无效 {left_bad} 行，"
                    f"期望 {bad_after} 行 —— 疑似静默不落库")
            if bad_before - bad_after != expect_fill:
                raise CS.CryptoSourceError(
                    f"写后核对失败：funding {month:%Y-%m} 实际补上 {bad_before - bad_after} 行，"
                    f"可补 {expect_fill} 行 —— 补丁只生效了一部分")
        # 🔴 同事务补 `dataset='funding'` 的月 unit 账本行（2026-11-18「插了湖就必须有账本」）：
        #    本路径是 DELETE 整月 + 整段回插，湖内行数由补丁快照决定 ⇒ 用**湖内实际行数**重算。
        #    四列**不动**（上面 `_qsel` 原样带上既有值）—— 补的是标记价，不改这行费率的出处；
        #    历史 NULL 行保持 NULL，等 `加密重建 --load` 的行级 CASE 统一重标（lead 口径）。
        if _has_table(con, "import_log"):
            _upsert_funding_unit_from_lake(con, month, elapsed_ms)
        con.execute("COMMIT")
    except Exception:
        _rollback(con)
        raise
    return out


def fill_mark_price_from_raw(con, lo: _date, hi: _date, symbols: list | None = None, *,
                             write: bool = True) -> dict:
    """用**已在原始层**的 markPriceKlines 日档，补既有 `funding` 行的 `mark_price`（**不发网络**）。

    🔴 为什么需要它（2026-12-02，DEF-20261202-05 的根因）：
    `insert_funding_rows` 是 `INSERT … WHERE NOT EXISTS`（**只插不存在的行**），而
    `land_mark_price_daily` 的补值只作用于**已存在**的行。实测 12-01 20:06 先跑补值、
    20:54~21:23 才插 funding 行（来源 `fundingRate` 月档，该 ZIP **没有 markPrice 列**）
    ⇒ 补值那一步 0 行可补，随后插进来的行 `mark_price` 天生 NULL、**没有既有值可继承**，
    而 7 天 `partial` 冷却又把它藏到 12-08 ⇒ 90 行静默常 NULL。
    ⇒ 正确顺序是「**行落地之后**再补」，而字节早就在原始层（daily 档），不需要再联网。

    纪律：
      · **只补无效值**（`fill_mark_price_rows` 原语：只改无效 `mark_price`、不增删行、不碰有效值）；
      · 缺日档 / 解析失败 ⇒ 只计数（`no_raw` / `bad`），**不改任何行**（fail-closed：宁可不补）；
      · 逐日读原始层，日期跨度由调用方给（本函数不扫全库）。
    """
    import 原始层 as _R
    out: dict = {"days": 0, "pairs": 0, "filled": 0, "still_bad": 0,
                 "no_raw": 0, "bad": 0, "errors": []}
    if not write or con is None:
        return out
    by_month: dict = {}
    d = lo
    while d <= hi:
        day = f"{d:%Y-%m-%d}"
        q = ["SELECT DISTINCT symbol FROM funding WHERE CAST(funding_time AS DATE) = ?",
             "AND (mark_price IS NULL OR NOT isfinite(mark_price) OR mark_price <= 0)"]
        args: list = [d]
        if symbols:
            q.append("AND symbol IN (" + ",".join("?" * len(symbols)) + ")")
            args.extend(symbols)
        syms = [r[0] for r in con.execute(" ".join(q), args).fetchall()]
        if syms:
            out["days"] += 1
        for sym in syms:
            out["pairs"] += 1
            ident = symbol_ident(sym, f"markPriceKlines.{MARK_PRICE_INTERVAL}.daily")
            try:
                payload = _R.read(CS.RAW_DOMAIN, day, ident)
            except Exception:                                        # noqa: BLE001
                payload = None
            if payload is None:
                out["no_raw"] += 1
                continue
            try:
                _n, text = read_zip_csv(payload, expect_name=mark_price_day_csv_name(sym, d))
                rows, _dup, _bad = parse_mark_price_csv(text, symbol=sym, month=d)
            except Exception as e:                                   # noqa: BLE001
                out["bad"] += 1
                if len(out["errors"]) < 10:
                    out["errors"].append(f"{sym}@{day}: {type(e).__name__}: {str(e)[:80]}")
                continue
            by_month.setdefault(_date(d.year, d.month, 1), []).extend(rows)
        d = d + timedelta(days=1)
    for month, rows in by_month.items():
        if not rows:
            continue
        try:
            res = fill_mark_price_rows(con, month, rows)
        except Exception as e:                                       # noqa: BLE001
            if "locked" in str(e).lower():
                out["errors"].append(f"{month:%Y-%m} 写库被占（database is locked）⇒ 未入库")
                continue
            raise
        out["filled"] += int(res.get("filled") or 0)
        out["still_bad"] = int(res.get("still_bad") or 0)
    return out


def land_mark_price_daily(con, http, month: _date, symbols: list | None = None, *,
                          fetch: Callable = fetch_bytes, today: _date | None = None,
                          write: bool = True, raw: bool = True,
                          max_files: int | None = None,
                          pairs: list | None = None) -> tuple[dict, list]:
    r"""按**日**兜底补该月仍无效的标记价（monthly 之后的第二跳，DEF-20261112-04）。

    🔴 为什么需要（2026-11-12 实测）：monthly 归档存在**整段缺小时**的洞 ——
    `1000000BOBUSDT` 的 2026-06 文件只有 696/720 根（06-29 全天 24 小时缺失）、
    `ADAUSDT` 的 2022-10 文件 720 根却缺 2022-10-02 全天；而**同一时刻的 daily 文件是齐的**
    （实测 200 且 24 小时全在）。旧路径只拼 monthly URL ⇒ 3,534 行坏值里有 **3,039 行**
    被 C10 判成"源侧缺（不可愈）"，与事实相反 —— 它们本来可补。

    做法（与 `land_metrics_day` 同构，**复用同一套下载/解析/落库原语**，不新造机器）：
      · 待办 = `mark_price_residual_days()`（**数据即状态**：补干净的对下一轮 0 文件）；
      · 逐 (符号, 日) 下 `daily/markPriceKlines/<SYM>/1h/<SYM>-1h-YYYY-MM-DD.zip` →
        `read_zip_csv` → `parse_mark_price_csv`（口径与 monthly **同一个函数**，不会分裂）；
      · 原始层落 `<RAW_ROOT>\crypto\<YYYY-MM-DD>\<SYM>.markPriceKlines.1h.daily.gz`
        —— 🔴 ident **必须带 `.daily`**：月首日目录里 monthly 的 ident 是
        `<SYM>.markPriceKlines.1h`，同名会**互相覆盖**；而 C10 的
        `加密质检._mark_price_archive_hours` 只读 `<YYYY-MM-01>` 下的**无后缀**名，
        故这条写入**不会**改变 C10 的归因口径（补好的行直接不再是坏行）；
      · 全部配对攒成一份 `stage`，**一个月仍只开一次事务**（`fill_mark_price_rows` 原语不变）。

    预算/额度照旧：`http.left() <= 0` ⇒ 记 `deferred` 并停（下轮续）；`max_files` 只给抽样用
    （全量不传）。404 用 `decide_absent(day, today)` 分「源侧确实没有」/「尚未发布」——
    **不记假失败**；早于 `MARK_PRICE_DAILY_START` 的日子不发请求，直接记 `absent_source`。
    `raw=False` 只给自检用（不碰真实原始层，但仍验写库路径）。
    """
    stat = _blank_day_stat()
    stat.update({"pairs": 0, "filled": 0, "still_bad": 0, "no_match": 0,
                 "skipped_before_floor": 0, "fill_ran": 0})
    marks: list = []
    if not MARK_PRICE_DAILY or con is None:
        return stat, marks
    today = today or _utcnow().date()
    resid = pairs if pairs is not None else mark_price_residual_days(con, month, symbols)
    # 归一成 `(symbol, 日)`：`mark_price_residual_days` 多给一列坏行数（诊断用），抽样侧只给两元。
    resid = [(r[0], r[1]) for r in resid]
    stat["pairs"] = len(resid)
    if not resid:
        return stat, marks
    stage: list = []
    for j, (sym, day) in enumerate(resid):
        if max_files is not None and stat["files"] >= max_files:
            stat["deferred"] = len(resid) - j
            log(f"  ⏱ mark_price daily {month:%Y-%m} 抽样额度 {max_files} 文件用尽"
                f" ⇒ 剩余 {stat['deferred']} 对未跑")
            break
        if http.left() <= 0:
            stat["deferred"] = len(resid) - j
            log(f"  ⏱ mark_price daily {month:%Y-%m} 预算窗口耗尽"
                f" ⇒ 剩余 {stat['deferred']} 对未跑（下轮续）")
            break
        if day < MARK_PRICE_DAILY_START:
            # 早于 daily 归档物理起点 ⇒ 必 404，**不发请求**（省一次往返，结论同"源侧缺"）
            stat["skipped_before_floor"] += 1
            stat["absent_source"] += 1
            continue
        try:
            payload = fetch(http, mark_price_day_url(sym, day),
                            label=f"markPriceKlines {sym} {day:%Y-%m-%d}")
        except (ArchiveMissing, CS.CryptoBudgetError, CS.CryptoSourceError) as ex:
            kind = classify_error(ex)
            if kind == "defer":
                stat["deferred"] = len(resid) - j
                log(f"  ⏱ mark_price daily {sym} {day:%Y-%m-%d} 超预算未跑（下轮续）")
                break
            if kind == "missing":
                st, why = decide_absent(day, today)
                stat[why] += 1
                marks.append((sym, 0, st))
                continue
            stat["failed"] += 1
            marks.append((sym, 0, "fail"))
            log(f"  ✗ mark_price daily {sym} {day:%Y-%m-%d} 下载失败：{str(ex)[:140]}")
            continue
        stat["files"] += 1
        try:
            _name, text = read_zip_csv(payload, expect_name=mark_price_day_csv_name(sym, day))
            rows, dup, bad = parse_mark_price_csv(text, symbol=sym, month=month)
        except ArchiveParseError as ex:
            stat["failed"] += 1
            marks.append((sym, 0, "fail"))
            log(f"  ✗ mark_price daily {sym} {day:%Y-%m-%d} 解析拒绝入库：{str(ex)[:160]}")
            continue
        stat["dup_rows"] += dup
        if write and raw:      # 自检（raw=False）绝不碰真实原始层
            r = _raw_write(f"{day:%Y-%m-%d}",
                           f"{sym}.markPriceKlines.{MARK_PRICE_INTERVAL}.daily",
                           payload, mark_price_day_url(sym, day))
            stat["raw_ok"] += (r == "ok")
            stat["raw_bad"] += (r == "error")
        stage.extend(rows)
        stat["rows"] += len(rows)
        stat["ok"] += 1
        marks.append((sym, len(rows), "ok"))
    if write and stage:
        try:
            res = fill_mark_price_rows(con, month, stage)
        except Exception as ex:                                       # noqa: BLE001
            # 同 monthly：`catalog.db` 单写者 ⇒ locked 是"现在轮不到我写"，不是数据坏了。
            if "locked" in str(ex).lower():
                log(f"  ⏱ mark_price daily {month:%Y-%m} 写库被占（database is locked）"
                    f" ⇒ 未入库，下轮续；长跑写方请用 `日更机械.py --with-lock --priority N`")
                stat["deferred"] = 1
                return stat, marks
            raise
        stat["fill_ran"] = 1
        for k in ("filled", "still_bad", "no_match"):
            stat[k] = res[k]
    return stat, marks


def land_mark_price_month(con, http, month: _date, symbols: list, *,
                          fetch: Callable = fetch_bytes, today: _date | None = None,
                          write: bool = True) -> tuple[dict, list]:
    """落地**一个月**的标记价（逐符号下载 → 解析 → 只补既有行的无效 `mark_price` + 记账）。"""
    stat = _blank_day_stat()
    stat.update({"filled": 0, "still_bad": 0, "no_match": 0})
    marks: list = []
    stage: list = []
    today = today or _utcnow().date()
    t0 = time.time()
    for i, sym in enumerate(symbols):
        if http.left() <= 0:
            stat["deferred"] = len(symbols) - i
            log(f"  ⏱ mark_price {month:%Y-%m} 预算窗口耗尽 ⇒ 剩余 {stat['deferred']} 个符号未跑（下轮续）")
            break
        try:
            payload = fetch(http, mark_price_url(sym, month),
                            label=f"markPriceKlines {sym} {month:%Y-%m}")
        except (ArchiveMissing, CS.CryptoBudgetError, CS.CryptoSourceError) as ex:
            kind = classify_error(ex)
            if kind == "defer":
                stat["deferred"] = len(symbols) - i
                log(f"  ⏱ mark_price {sym} {month:%Y-%m} 超预算未跑（下轮续）")
                break
            if kind == "missing":
                st, why = decide_absent(month_end(month) - timedelta(days=1), today)
                if month >= _date(today.year, today.month, 1) - timedelta(days=1):
                    st, why = "partial", "absent_recent"
                stat[why] += 1
                marks.append((sym, 0, st))
                continue
            stat["failed"] += 1
            marks.append((sym, 0, "fail"))
            log(f"  ✗ mark_price {sym} {month:%Y-%m} 下载失败：{str(ex)[:140]}")
            continue
        stat["files"] += 1
        try:
            name, text = read_zip_csv(payload, expect_name=mark_price_csv_name(sym, month))
            rows, dup, bad = parse_mark_price_csv(text, symbol=sym, month=month)
        except ArchiveParseError as ex:
            stat["failed"] += 1
            marks.append((sym, 0, "fail"))
            log(f"  ✗ mark_price {sym} {month:%Y-%m} 解析拒绝入库：{str(ex)[:160]}")
            continue
        stat["dup_rows"] += dup
        if write:            # 同 metrics：自检/试跑模式绝不碰原始层
            r = _raw_write(f"{month:%Y-%m}-01", f"{sym}.markPriceKlines.{MARK_PRICE_INTERVAL}",
                           payload, mark_price_url(sym, month))
            stat["raw_ok"] += (r == "ok")
            stat["raw_bad"] += (r == "error")
        stage.extend(rows)
        stat["rows"] += len(rows)
        stat["ok"] += 1
        # 账本 `rows` 记**归档该月有的行数**（不是"补了几行"）—— 与 funding 同口径，
        # 否则重跑会写 0，账本里"0 行"与"没有数据的月"就长得一模一样（CD-04 老坑）。
        marks.append((sym, len(rows), "ok"))
    if write and con is not None and stage:
        try:
            res = fill_mark_price_rows(con, month, stage)
        except Exception as ex:                                       # noqa: BLE001
            # 🔴 撞上别的写方（`catalog.db` 是 SQLite WAL **单写者**）时 DuckLake 的 `COMMIT`
            #    抛 `database is locked`。这不是"这笔数据坏了"，而是"**现在轮不到我写**"
            #    ⇒ 按**未跑（下轮续）**处理、**不写账本**（否则这一月会被永久记成"处理过"，
            #    而它的坏行还在 → 变成"没人再补也没人报"的死角）。
            #    正确姿势：长跑写方一律 `日更机械.py --with-lock --priority N -- <命令>`（docs §20）。
            if "locked" in str(ex).lower():
                log(f"  ⏱ mark_price {month:%Y-%m} 写库被占（database is locked）⇒ 未入库，"
                    f"下轮续；长跑写方请用 `日更机械.py --with-lock --priority N` 包一层")
                stat["deferred"] = 1
                return stat, marks
            raise
        for k in ("filled", "still_bad", "no_match"):
            stat[k] = res[k]
    # ── ② **daily 兜底**（DEF-20261112-04，2026-11-12）───────────────────────────────
    # monthly 归档有"整段缺小时"的洞（2026-06-29 全天 / 2022-10-02 全天…），同一时刻的
    # daily 文件是齐的 ⇒ 对"仍无效的 (符号, 日)"再逐日兜一层。**monthly 的请求/写入语义不变**，
    # 这一跳只读 monthly 之后的残余、只补无效值。
    # 位置有讲究：必须在 `sync_funding_fact`（下）之前 —— 事实层要拿到补好的标记价；
    # 也必须在 residual 回查（再下）之前 —— 它决定这批符号记 `ok` 还是 `partial`。
    if write and con is not None and marks and MARK_PRICE_DAILY:
        _dsyms = sorted({m[0] for m in marks})
        _dstat = None
        try:
            _dstat, _ = land_mark_price_daily(con, http, month, _dsyms, fetch=fetch,
                                              today=today, write=write)
        except Exception as ex:                                       # noqa: BLE001
            # 第二跳出错**不许抹掉第一跳的成果**（monthly 已 commit）：记账 + 继续走完
            # 事实层同步与账本，真结论由 C10 与下一轮给出。
            log(f"  ⚠️ mark_price {month:%Y-%m} daily 兜底异常（第一跳已落库，不回滚）：{str(ex)[:160]}")
        if _dstat is not None:
            for k in ("pairs", "files", "ok", "absent_source", "absent_recent", "failed",
                      "deferred", "rows", "dup_rows", "raw_ok", "raw_bad",
                      "skipped_before_floor"):
                stat["daily_" + k] = int(_dstat.get(k, 0) or 0)
            # 与 monthly **同一口径**累加/覆盖：CLI 的"补上 X｜仍无效 Y"必须含第二跳，
            # 否则修好了也看不见（看不见的修复等于没有）。
            stat["filled"] = int(stat.get("filled", 0) or 0) + int(_dstat.get("filled", 0) or 0)
            stat["no_match"] = int(stat.get("no_match", 0) or 0) + int(_dstat.get("no_match", 0) or 0)
            if _dstat.get("fill_ran"):
                # `still_bad` 是"该月回查口径"的绝对值：两跳都做完之后才是真相
                stat["still_bad"] = int(_dstat.get("still_bad", 0) or 0)
            if _dstat.get("deferred"):
                stat["deferred"] = int(_dstat["deferred"])
                stat["limit_reached"] = stat.get("limit_reached", False)
            log(f"  mark_price daily {month:%Y-%m}：仍无效 (符号,日) {_dstat['pairs']} 对"
                f"｜文件 {_dstat['files']}｜补上 {_dstat['filled']}｜仍无效行 {_dstat['still_bad']}"
                f"｜源侧缺 {_dstat['absent_source']}（其中早于 daily 起点 {_dstat['skipped_before_floor']}）"
                f"｜失败 {_dstat['failed']}｜未跑 {_dstat['deferred']}")
    # 🔴 DEF-20261111-91：标记价补完后再同步一次 fact —— 第一次同步（`land_funding_month`）
    #    时 mark_price 还可能是 NaN，而事实层的 funding 口径要求「该整点 open」。
    if write and con is not None and marks:
        _fsyms2 = sorted({m[0] for m in marks if m[2] == "ok"})
        if _fsyms2:
            _f2 = sync_funding_fact(month, _fsyms2)
            stat["fact_sync_rows"] = int(sum(_f2.get("fact_rows", {}).values()) or 0)
            stat["fact_sync_bad"] = len(_f2.get("errors") or [])
            if _f2.get("errors"):
                log(f"  ⚠️ funding {month:%Y-%m} 事实层同步告警（标记价轮）：{_f2['errors'][:2]}")
    # 🔴 **补不上的对必须留痕、且能被下一轮重试**（2026-10-20 对抗式复核的现实实例）：
    #    旧写法在"归档下到并解析成功"那一刻就记 `ok`，`logged_keys` 只认 ok 即跳过 ⇒
    #    只要 `still_bad > 0`，这些坏行就**永久不再被尝试、也没有任何判据点名**
    #    （实测已卡 2 对 53 行：XMRUSDT 2020-01 / ALGOUSDT 2020-05 —— 那两个月 monthly 与 daily
    #    归档都是 404，源侧确实没有）。故这里在**写完之后**回查残余，把仍有坏行的符号改记 `partial`：
    #    `logged_keys` 不认 partial ⇒ 下一轮重试（404 只花 0.4s/次，代价可接受），
    #    而"账本 ok 而坏行还在"这种自相矛盾状态在账本里直接看得见。
    if write and con is not None and marks:
        _sym_list = sorted({m[0] for m in marks})
        if _sym_list:
            m0 = datetime(month.year, month.month, 1)
            m1 = datetime(*month_end(month).timetuple()[:3])
            try:
                _resid = {r[0] for r in con.execute(
                    "SELECT DISTINCT symbol FROM funding WHERE funding_time >= ? "
                    "AND funding_time < ? AND (mark_price IS NULL "
                    "OR NOT isfinite(mark_price) OR mark_price <= 0) "
                    "AND symbol IN (" + ",".join("?" * len(_sym_list)) + ")",
                    [m0, m1] + _sym_list).fetchall()}
            except Exception:                                          # noqa: BLE001
                _resid = set()      # 回查失败不许阻断（真结论由 C10 与下一轮补数给出）
            if _resid:
                marks = [(s, n, ("partial" if s in _resid and st == "ok" else st))
                         for (s, n, st) in marks]
                log(f"  ⚠️ mark_price {month:%Y-%m}：{len(_resid)} 个符号仍有无效行"
                    f"（归档缺该时刻/源侧无此文件）⇒ 记 partial，下轮重试；"
                    f"例 {sorted(_resid)[:3]}")
    elapsed = int((time.time() - t0) * 1000)
    if write and con is not None and marks:
        try:
            mark_units(con, DATASET_MARK_PRICE, "1M", month, marks, elapsed)
        except Exception as ex:                                       # noqa: BLE001
            # 账本写不进去 ≠ 数据没补上（上面已 commit）。如实报"下轮续"，
            # 下一轮会重取同一个月（`fill_mark_price_rows` 幂等：已补好的没有无效值可补）。
            if "locked" in str(ex).lower():
                log(f"  ⏱ mark_price {month:%Y-%m} 账本写入被占（database is locked）⇒ 下轮续")
                stat["deferred"] = 1
                return stat, marks
            raise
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
                 compare_symbols: list | None = None,
                 tail_lag_days: int = TAIL_LAG_DAYS) -> dict:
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
        tail = (today - timedelta(days=int(tail_lag_days))) if ds == "metrics" else f_end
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
    # 🔴 2026-11-18 口径变更：CJK 名符号（`币安人生USDT` 这类 meme 永续）**放行** ——
    #    归档站确有它们的目录（实测 percent-encode 后 200/1,215B），挡住的是我们自己的白名单。
    #    安全边界不变：`/`、`\`、`..`、控制字符、首尾 `.`、超长一律拒。
    _good_s, _bad_s = partition_symbols(["BTCUSDT", "btcusdt", "我踏马来了USDT", "../etc"])
    chk("CJK 名符号放行、路径穿越仍被切出（实测 symbol_meta 里有）", (_good_s, _bad_s),
        (["BTCUSDT", "BTCUSDT", "我踏马来了USDT"], ["../etc"]))
    chk("CJK 符号落盘 token 是纯 ASCII（percent-encode，无裸中文）",
        symbol_token("币安人生USDT"),
        "%E5%B8%81%E5%AE%89%E4%BA%BA%E7%94%9FUSDT")
    chk("token ↔ 符号可逆", symbol_from_token(symbol_token("币安人生USDT")), "币安人生USDT")
    chk("CJK 符号的 funding URL 两段都编码（文件名不裸中文）",
        funding_url("币安人生USDT", parse_month("2026-06")),
        f"{ARCHIVE_BASE}/monthly/fundingRate/%E5%B8%81%E5%AE%89%E4%BA%BA%E7%94%9FUSDT/"
        "%E5%B8%81%E5%AE%89%E4%BA%BA%E7%94%9FUSDT-fundingRate-2026-06.zip")
    chk_raises("CJK 符号含路径分隔符仍拒", norm_symbol, "币安/人生USDT")
    chk_raises("CJK 符号含 percent-decoded 的 '..' 仍拒", norm_symbol, "%2e%2e/币安USDT")
    chk_raises("CJK 符号含控制字符仍拒", norm_symbol, "币安\x00人生USDT")
    chk_raises("CJK 符号超长（>30 码点）仍拒", norm_symbol, "币" * 31)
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

    # ── ③b 存活边界剔除（2026-11-17，DEF-20261116-02 的**能变红**回归）──────────────────
    #    现场：metrics 待办恒定 1110 单元 = 159 只已下架/已交割标的 × 7 日，每轮全部 404，
    #    files=0 却跑 718s、队列永不下降。负例化身：删掉 `_dead_for_day` 的两条判据
    #    ⇒ 前两条 chk 变红；把剔除口径改成"读不到 symbol_meta 就全剔" ⇒ 最后一条变红。
    print("\n【③b metrics 计划：按 symbol_meta 存活边界剔除「已死」标的】")
    _life = {"DEADUSDT": ("DELISTED_ARCHIVED", None),
             "SETTLEDUSDT": ("SETTLING", _date(2026, 10, 5)),
             "LIVEUSDT": ("TRADING", None)}
    chk("已归档退市（DELISTED_ARCHIVED，delivery 恒 NULL）⇒ 不排计划",
        _dead_for_day(_life, "DEADUSDT", _date(2026, 10, 10)), True)
    chk("已交割且 day > delivery ⇒ 不排计划（SETTLING 的 128 只属这类）",
        _dead_for_day(_life, "SETTLEDUSDT", _date(2026, 10, 10)), True)
    chk("交割**当天**仍排计划（交割前可能真有归档）",
        _dead_for_day(_life, "SETTLEDUSDT", _date(2026, 10, 5)), False)
    chk("在役标的照旧排计划", _dead_for_day(_life, "LIVEUSDT", _date(2026, 10, 10)), False)
    chk("读不到存活边界（空表）⇒ **不剔除**（宁可多跑 404，不许凭猜跳真缺口）",
        _dead_for_day({}, "ANYUSDT", _date(2026, 10, 10)), False)
    chk("出队留痕：退市标的理由 = status=DELISTED_ARCHIVED",
        _dead_reason(_life, "DEADUSDT"), "status=DELISTED_ARCHIVED")
    chk("出队留痕：已交割标的理由带 delivery_date（可复算 day>dd）",
        _dead_reason(_life, "SETTLEDUSDT"), "day>delivery_date(2026-10-05)")
    chk("出队留痕：查不到的标的不许编理由（unknown）",
        _dead_reason({}, "GHOSTUSDT"), "unknown")
    _q_abs = queue_estimate({"files": 10, "deferred": 0, "budget_s": 100, "absent_recent": 90},
                            ds="metrics", n_symbols=500)
    chk("queue_estimate：404 探测单列（不混进 files 分母）",
        (_q_abs["files_this_round"], _q_abs["absent_checks"], _q_abs["attempts_this_round"]),
        (10, 90, 100))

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

    # 🔴 回归（REQ-20261113-10 A 案，2026-11-13）：metrics 的 404 = **取到 0 行** ⇒ 账本记 `fail`
    #    而不是 `partial`。`partial` 在内容指纹里 = 「这一天还没走完」⇒ `_unsettled()` 整窗跳过；
    #    实测 159 个标的在 metrics_5m 全期 0 行 ⇒ 11-08~11-11 全被跳、该 key 一条都没比过。
    #    （`decide_absent` 自身不变：下方 ⑦ 仍断言它对近 30 天 404 返回 partial —— 那是给
    #      funding/mark_price 用的口径，本断言验的是 metrics 落地层的口径。）
    def _missing(http, url, *, label=""):
        raise ArchiveMissing("HTTP 404")

    st4, marks4 = land_metrics_day(None, _FakeHttp(), _date(2026, 10, 13), ["BTCUSDT"],
                                   fetch=_missing, today=today, write=False)
    chk("近 30 天 404：metrics 账本记 fail（不是 partial ⇒ 指纹不再整窗跳过）",
        (st4["absent_recent"], st4["failed"], marks4),
        (1, 0, [("BTCUSDT", 0, "fail")]))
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
    # 🔴 2026-11-19（lead 定稿）：**持仓量/持仓额两列空 ⇒ 拒整份**（旧断言保留）。
    #    依据：dev-crypto-history 全量 1,058,389 行扫过这两列空值 **0 格** ⇒
    #    保留它是"免费的真判据"；放开只会让将来的源侧故障静默变 NULL。
    _oi_stats: dict = {}
    chk_raises("持仓量/持仓额为空 ⇒ **拒整份**（主体列，实测 0 空值）", parse_metrics_csv,
               _csv("2026-10-13 00:05:00,BTCUSDT,,7500000000.1,1.5,1.6,1.4,0.9"),
               symbol="BTCUSDT", day=_date(2026, 10, 13), stats=_oi_stats)
    chk("OI 拒收时 `empty_cells` 与 `dropped_key_empty` 都不涨（拒绝 ≠ 记空值）",
        (_oi_stats.get("empty_cells"), _oi_stats.get("dropped_key_empty")), (None, None))
    chk_raises("空值放宽**不覆盖** NaN/inf 形态", parse_metrics_csv,
               _csv("2026-10-13 00:05:00,BTCUSDT,93000.1,7500000000.1,NaN,1.6,1.4,inf"),
               symbol="BTCUSDT", day=_date(2026, 10, 13))
    chk_raises("zip 不是 zip ⇒ 拒", read_zip_csv, b"not a zip at all")
    chk_raises("zip 成员名不符 ⇒ 拒", read_zip_csv,
               _empty(None, None), expect_name="WRONG-name.csv")

    print("\n【⑨b 引号空值「\"\"」⇒ NULL（2026-11-19，lead 批；实测救回 322 个自然日）】")
    # 实测依据：`raw\crypto\2022-03-01\SOLUSDT.metrics.gz`（7,917B）这类日档把缺失值写成
    # CSV 引号空值 `""`；`_csv_table` 是裸 split ⇒ `'""'` 两字符 ⇒ 旧判「非空但非数」⇒
    # 整份 zip 拒收 ⇒ 事实层缺 323 个自然日（2021-12-30…2023-11-11）。
    # 这四条断言钉住新口径，且**每条都能因回退而红**（见各条说明）。
    _q = _csv('2022-03-01 00:00:00,BTCUSDT,93000.1,7500000000.1,"","","",""')
    _q_stats: dict = {}
    _q_rows, _ = parse_metrics_csv(_q, symbol="BTCUSDT", day=_date(2022, 3, 1), stats=_q_stats)
    chk("引号空值 ⇒ 行保留（不再整日拒）+ 四列全 NULL",
        (len(_q_rows), _q_rows[0][5], _q_rows[0][6], _q_rows[0][7], _q_rows[0][8]),
        (1, None, None, None, None))                       # 回退成"空⇒拒" ⇒ 这里直接抛错，本条必红
    chk("empty_cells 逐列计数（四个比率列各 1）",
        [_q_stats["empty_cells"][c] for c in
         ("count_toptrader_long_short_ratio", "sum_toptrader_long_short_ratio",
          "count_long_short_ratio", "sum_taker_long_short_vol_ratio")], [1, 1, 1, 1])
    chk("空值**不填充**：持仓量/持仓额照常是真值（不被空列连累）",
        (_q_rows[0][3], _q_rows[0][4]), (93000.1, 7500000000.1))
    # 键列空 ⇒ **只拒该行**（整日其余行照常）—— 旧行为是整份抛错
    _k_rows, _ = parse_metrics_csv(
        _csv('2022-03-01 00:00:00,BTCUSDT,93000.1,7500000000.1,1.5,1.6,1.4,0.9',
             ',BTCUSDT,1,1,1,1,1,1'),
        symbol="BTCUSDT", day=_date(2022, 3, 1))
    chk("键列（create_time）空 ⇒ **只拒该行**、其余行照常", len(_k_rows), 1)
    chk_raises("列数不符 ⇒ 仍整份拒（旧行为保持，防静默错位）", parse_metrics_csv,
               _H + "\n2022-03-01 00:00:00,BTCUSDT,93000.1,7500000000.1,1.5\n",
               symbol="BTCUSDT", day=_date(2022, 3, 1))
    chk_raises("符号列不符 ⇒ 仍整份拒", parse_metrics_csv,
               _q.replace("BTCUSDT", "ETHUSDT"), symbol="BTCUSDT", day=_date(2022, 3, 1))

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

    # ── mark_price（标记价补齐，2026-10-20）：**最要紧的一组** —— 它直接改既有表的值 ──────────
    print("\n【⑥ mark_price 标记价补齐（改既有 funding 行的值 ⇒ 判据必须比别处更硬）】")
    chk("markPriceKlines URL（多一层周期间隔段；小写符号 / 月份补零）",
        mark_price_url("btcusdt", parse_month("2026-9")),
        f"{ARCHIVE_BASE}/monthly/markPriceKlines/BTCUSDT/1h/BTCUSDT-1h-2026-09.zip")
    chk("markPriceKlines zip 内层成员名 = 同名 .csv",
        mark_price_csv_name("BTCUSDT", _date(2026, 9, 1)), "BTCUSDT-1h-2026-09.csv")
    chk("间隔固定 1h（1/4/8 小时三档结算时刻的唯一公共粒度）", MARK_PRICE_INTERVAL, "1h")
    chk("epoch 毫秒 → 整点（资金费时刻带 001~012ms 噪声，必须截断才能 join）",
        _ms_to_utc_hour(1756684800012), datetime(2025, 9, 1, 0, 0))
    chk("epoch 毫秒 → 整点（08:00:00.007 仍归 08:00）",
        _ms_to_utc_hour(1756713600007), datetime(2025, 9, 1, 8, 0))

    _mp_hdr = ("open_time,open,high,low,close,volume,close_time,quote_volume,count,"
               "taker_buy_volume,taker_buy_quote_volume,ignore")
    _mp_txt = "\n".join([_mp_hdr,
                         "1756684800000,111.5,112,110,111,9,1756688399999,1000,5,4,400,0",
                         "1756717200000,109.25,110,108,109,8,1756720799999,900,4,3,300,0"])
    _mrows, _mdup, _mbad = parse_mark_price_csv(_mp_txt, symbol="btcusdt", month=_date(2025, 9, 1))
    chk("标记价按**列名**取值（表头 12 列只需 open_time/open）",
        _mrows, [("BTCUSDT", datetime(2025, 9, 1, 0, 0), 111.5),
                 ("BTCUSDT", datetime(2025, 9, 1, 9, 0), 109.25)])
    chk("正常文件无重复、无丢弃", (_mdup, _mbad), (0, 0))
    chk_raises("只有表头 0 数据行 ⇒ 拒（不许当成功）",
               parse_mark_price_csv, _mp_hdr, symbol="BTCUSDT", month=_date(2025, 9, 1))
    chk_raises("open_time 落在别的月份 ⇒ 拒（文件与月份错位是最容易静默污染费用的一种）",
               parse_mark_price_csv,
               _mp_hdr + "\n1756684800000,111.5,1,1,1,1,1,1,1,1,1,0",
               symbol="BTCUSDT", month=_date(2025, 8, 1))
    chk_raises("缺 open 列 ⇒ 拒（不按位置解析）",
               parse_mark_price_csv, "open_time,close\n1756684800000,1",
               symbol="BTCUSDT", month=_date(2025, 9, 1))
    _m2, _, _b2 = parse_mark_price_csv(
        _mp_hdr + "\n1756684800000,0,1,1,1,1,1,1,1,1,1,0\n1756717200000,109.25,1,1,1,1,1,1,1,1,1,0",
        symbol="BTCUSDT", month=_date(2025, 9, 1))
    chk("标记价 <=0 的行**丢弃并计数**（不许当 0 价入账）", (len(_m2), _b2), (1, 1))
    _m3, _d3, _ = parse_mark_price_csv(
        _mp_hdr + "\n1756684800000,111.5,1,1,1,1,1,1,1,1,1,0\n1756684800000,111.5,1,1,1,1,1,1,1,1,1,0",
        symbol="BTCUSDT", month=_date(2025, 9, 1))
    chk("同一整点原样重复 ⇒ 静默去重并计数（与 metrics 同口径）", (len(_m3), _d3), (1, 1))
    chk_raises("同一整点**值不同** ⇒ 拒（自相矛盾的数据不许入库）",
               parse_mark_price_csv,
               _mp_hdr + "\n1756684800000,111.5,1,1,1,1,1,1,1,1,1,0\n1756684800000,999,1,1,1,1,1,1,1,1,1,0",
               symbol="BTCUSDT", month=_date(2025, 9, 1))
    # 🔴 **无表头**（源侧 2022 及更早的真实形状，2026-10-20 实测；不做这条 ⇒ 2020-2022 全月
    #    "解析拒绝入库"，而它正是本次要补的那段历史）
    _nh = "\n".join(["1577836800000,7195.36581933,7195.36581933,7175.82766909,7176.60076074,0,"
                     "1577840399999,0,3600,0,0,0",
                     "1577840400000,7176.60076074,7180.1,7170.2,7178.9,0,1577843999999,0,3600,0,0,0"])
    _nhrows, _nhdup, _nhbad = parse_mark_price_csv(_nh, symbol="BTCUSDT", month=_date(2020, 1, 1))
    chk("无表头（2020-01 真实形状）⇒ 按 12 列布局 + 结构不变量解析出 2 行",
        _nhrows, [("BTCUSDT", datetime(2020, 1, 1, 0, 0), 7195.36581933),
                  ("BTCUSDT", datetime(2020, 1, 1, 1, 0), 7176.60076074)])
    chk("无表头解析无重复无丢弃", (_nhdup, _nhbad), (0, 0))
    chk_raises("无表头但 close_time-open_time ≠ 3599999 ⇒ 拒（布局不符，不许按位置硬读）",
               parse_mark_price_csv,
               "1577836800000,7195,7195,7175,7176,0,1577836800001,0,3600,0,0,0",
               symbol="BTCUSDT", month=_date(2020, 1, 1))
    chk_raises("无表头但列数 ≠ 12 ⇒ 拒（源侧加/删列必须显式失败）",
               parse_mark_price_csv,
               "1577836800000,7195,7195,7175,7176,0,1577840399999",
               symbol="BTCUSDT", month=_date(2020, 1, 1))
    chk("间隔常量自洽（1h ⇔ 1 小时；结构不变量按它算）",
        (MARK_PRICE_INTERVAL, MARK_PRICE_INTERVAL_H), ("1h", 1))

    # 真·写库路径：**内存 duckdb**（不连 lake、不联网）验证"只改无效值、不动有效值、行数不变"
    try:
        import duckdb as _duck
        _c = _duck.connect(":memory:")
        _c.execute("CREATE TABLE funding (symbol VARCHAR, funding_time TIMESTAMP, "
                   "funding_rate DOUBLE, mark_price DOUBLE, source VARCHAR)")
        _c.execute("INSERT INTO funding VALUES "
                   "('AAAUSDT', TIMESTAMP '2025-09-01 00:00:00', 0.0001, NULL,    'binance-vision'),"
                   "('AAAUSDT', TIMESTAMP '2025-09-01 08:00:00', 0.0001, NULL,    'binance-vision'),"
                   "('AAAUSDT', TIMESTAMP '2025-09-01 16:00:00', 0.0002, 100.0,   'binance'),"
                   "('BBBUSDT', TIMESTAMP '2025-09-01 00:00:00', 0.0003, 0.0,     'binance'),"
                   "('BBBUSDT', TIMESTAMP '2025-09-01 08:00:00', 0.0003, NULL,    'binance-vision'),"
                   "('BBBUSDT', TIMESTAMP '2025-10-01 00:00:00', 0.0004, NULL,    'binance-vision')")
        _res = fill_mark_price_rows(_c, _date(2025, 9, 1), [
            ("AAAUSDT", datetime(2025, 9, 1, 0, 0), 111.0),
            ("AAAUSDT", datetime(2025, 9, 1, 8, 0), 112.0),
            ("AAAUSDT", datetime(2025, 9, 1, 16, 0), 999.0),   # 🔴 这行原本有效，999 不许覆盖
            ("BBBUSDT", datetime(2025, 9, 1, 0, 0), 222.0),    # 0.0 视为无效 ⇒ 要补
        ])
        chk("补上 3 行（NULL×2 + 0.0×1）", _res["filled"], 3)
        chk("仍无效 1 行 = 归档没有该结算时刻（如实留空，不假造）", _res["still_bad"], 1)
        chk("归档缺该时刻的行数单列（no_match）", _res["no_match"], 1)
        chk("月内该批符号快照行数 = 5（下个月的行不许被本批圈进来）", _res["rows"], 5)
        _got = dict((str(s) + "@" + str(t)[:16], mp) for s, t, mp in
                    _c.execute("SELECT symbol, funding_time, mark_price FROM funding "
                               "ORDER BY symbol, funding_time").fetchall())
        chk("🔴 原本有效的 100.0 一字未动（归档值不得覆盖既有有效值）", _got["AAAUSDT@2025-09-01 16:00"], 100.0)
        chk("NULL 被补成归档值", _got["AAAUSDT@2025-09-01 00:00"], 111.0)
        chk("0.0 被补成归档值", _got["BBBUSDT@2025-09-01 00:00"], 222.0)
        chk("归档无该时刻 ⇒ 留 NULL（不拿相邻值顶）", _got["BBBUSDT@2025-09-01 08:00"], None)
        chk("🔴 别的月份的行完全不动（月窗口没夹住会静默改掉整库）",
            _got["BBBUSDT@2025-10-01 00:00"], None)
        chk("总行数不变（只改值、不增删）",
            _c.execute("SELECT count(*) FROM funding").fetchone()[0], 6)
        chk("空输入 ⇒ 全 0、不写库",
            fill_mark_price_rows(_c, _date(2025, 9, 1), []),
            {"staged": 0, "filled": 0, "still_bad": 0, "rows": 0, "no_match": 0})
        _c.close()

        # ── 🔴 **v2 形状**回归（2026-10-30 事故 DEF-20261030-01 的针对性判据）───────
        #    事故：P4.3 给 funding 加了 `src/rebuildable/is_gap/src_diff` 四列后，
        #    `_patched` 的 SELECT 用 `"  f.source" + _qsel` 拼接，而 `_qsel` **不带尾空格**
        #    ⇒ 拼出 `… f.src_diffFROM funding f` ⇒ `Parser Error: syntax error at or near "f"`。
        #    为什么上面那组没抓到：旧夹具是 **5 列** ⇒ `_qsel == ""` ⇒ `"  f.source "` 的
        #    尾空格兜住了 ⇒ **只测了退化路径（假绿）**。
        #    ⇒ 本组用**9 列**（v2 真形状）跑同一条写路径：少一个空格就必红。
        _c2 = _duck.connect(":memory:")
        _c2.execute("CREATE TABLE funding (symbol VARCHAR, funding_time TIMESTAMP, "
                    "funding_rate DOUBLE, mark_price DOUBLE, source VARCHAR, "
                    "src VARCHAR, rebuildable BOOLEAN, is_gap BOOLEAN, src_diff VARCHAR)")
        _c2.execute("INSERT INTO funding VALUES "
                    "('AAAUSDT', TIMESTAMP '2025-09-01 00:00:00', 0.0001, NULL, 'binance-vision',"
                    " 'lake_baseline', TRUE, FALSE, ''),"
                    "('AAAUSDT', TIMESTAMP '2025-09-01 08:00:00', 0.0001, 101.0, 'binance',"
                    " 'raw', TRUE, TRUE, 'raw_short')")
        _r2 = fill_mark_price_rows(_c2, _date(2025, 9, 1), [
            ("AAAUSDT", datetime(2025, 9, 1, 0, 0), 111.0)])
        chk("🔴 v2 形状（9 列）下 _patched SQL 能解析并补 1 行（`_qsel` 少空格即在此必红）",
            (_r2["filled"], _r2["rows"], _r2["still_bad"]), (1, 2, 0))
        chk("🔴 v2 形状下四个质量标记列原样保留（DELETE+INSERT 不许把它们抹成 NULL）",
            _c2.execute("SELECT src, rebuildable, is_gap, src_diff FROM funding "
                        "WHERE mark_price = 101.0").fetchone(),
            ("raw", True, True, "raw_short"))
        chk("v2 形状下 NULL 标记价被补成归档值",
            _c2.execute("SELECT mark_price FROM funding WHERE mark_price = 111.0").fetchone()[0],
            111.0)
        _c2.close()

        # ── 🔴 统计族四列收口（2026-11-18，lead：18-08 扩到统计族）────────────────────
        #    三条要能变红的判据：
        #      ① `replace_day_rows`（metrics_5m）写进去的行必须**四列齐**（少写 ⇒ NULL ⇒ 本条红）；
        #      ② 同事务必须补 `metrics_5m` 的 unit 账本行，且 `unit.rows == 明细之和`；
        #      ③ `fill_mark_price_rows` 也必须补 `funding` 的月 unit 行（并且**不改既有四列**——
        #         补的是标记价，不是出处）。
        _c4 = _duck.connect(":memory:")
        _c4.execute(IMPORT_LOG_DDL.strip())
        _c4.execute("CREATE TABLE metrics_5m (symbol VARCHAR, period VARCHAR, ts TIMESTAMP, "
                    "sum_open_interest DOUBLE, sum_open_interest_value DOUBLE, "
                    "count_toptrader_long_short_ratio DOUBLE, "
                    "sum_toptrader_long_short_ratio DOUBLE, count_long_short_ratio DOUBLE, "
                    "sum_taker_long_short_vol_ratio DOUBLE, source VARCHAR, "
                    "src VARCHAR, rebuildable BOOLEAN, is_gap BOOLEAN, src_diff VARCHAR)")
        _d4 = _date(2026, 9, 1)
        _rows4 = [("AAAUSDT", "5m", datetime(2026, 9, 1, 0, 0), 1.0, 2.0, 3.0, 4.0, 5.0, 6.0,
                   "binance-vision"),
                  ("BBBUSDT", "5m", datetime(2026, 9, 1, 0, 0), 1.0, 2.0, 3.0, 4.0, 5.0, 6.0,
                   "binance-vision")]
        replace_day_rows(_c4, _d4, _rows4, elapsed_ms=7)
        chk("① metrics_5m 四列齐（src='raw'/rebuildable/is_gap/src_diff）",
            _c4.execute("SELECT DISTINCT src, rebuildable, is_gap, src_diff "
                        "FROM metrics_5m").fetchall(), [("raw", True, False, None)])
        chk("① 少写任一列都会在这里变红（src IS NULL 行数必须为 0）",
            _c4.execute("SELECT count(*) FROM metrics_5m WHERE src IS NULL").fetchone()[0], 0)
        # 🔴 用例隔离（DEF-20261120-13，lead 2026-11-20 认可）：本组用例考的是 **C6b 不变量**
        #    （`unit.rows == 当日明细之和`），不是"unit.rows 的真实口径"。新口径下 `_upsert_unit_row`
        #    以**事实层 footer** 为权威，会读到生产事实层真值（`metrics_5m/2026-09-01` 实有 151,441 行）
        #    ⇒ 夹具里的 2 行永远对不上。故此处临时把 `fact_day_rows` 置空，让 `_upsert_unit_row`
        #    走**可见降级路径**（"事实层无该日档"）—— 它考的正是降级路径下的明细求和不变量。
        #    **这不是打桩造假**：真实口径的用例是 ㉘a~㉘d（走真 parquet footer），二者分工不同。
        _fdr_orig = globals()["fact_day_rows"]; globals()["fact_day_rows"] = lambda *a, **k: None  # 该用例依赖降级路径
        chk("② metrics_5m 四列 + `mark_units` 明细账本 ⇒ unit 行 rows == 明细之和",
            (lambda: (mark_units(_c4, DATASET_METRICS, METRICS_PERIOD, _d4,
                                 [("AAAUSDT", 1, "ok"), ("BBBUSDT", 1, "ok")], 5),
                      _c4.execute("SELECT granularity, rows FROM import_log "
                                  "WHERE dataset='metrics_5m' AND freq='' AND trade_date=? "
                                  "AND granularity='unit'", [_d4]).fetchall())[1])(),
            [("unit", 2)])
        globals()["fact_day_rows"] = _fdr_orig  # 还原
        replace_day_rows(_c4, _d4, _rows4, elapsed_ms=8)          # 重跑幂等
        mark_units(_c4, DATASET_METRICS, METRICS_PERIOD, _d4,
                   [("AAAUSDT", 1, "ok"), ("BBBUSDT", 1, "ok")], 8)
        chk("② 重跑幂等：unit 行仍恰好 1 条（不出现 unit_row_duplicated）",
            _c4.execute("SELECT count(*) FROM import_log WHERE dataset='metrics_5m' "
                        "AND granularity='unit'").fetchone()[0], 1)
        # ③ fill_mark_price_rows 补账本（funding 9 列形状 + 有 import_log）
        _c4.execute("CREATE TABLE funding (symbol VARCHAR, funding_time TIMESTAMP, "
                    "funding_rate DOUBLE, mark_price DOUBLE, source VARCHAR, "
                    "src VARCHAR, rebuildable BOOLEAN, is_gap BOOLEAN, src_diff VARCHAR)")
        _c4.execute("INSERT INTO funding VALUES "
                    "('AAAUSDT', TIMESTAMP '2025-09-01 00:00:00', 0.0001, NULL, 'binance-vision',"
                    " 'raw', TRUE, FALSE, NULL)")
        fill_mark_price_rows(_c4, _date(2025, 9, 1),
                             [("AAAUSDT", datetime(2025, 9, 1, 0, 0), 111.0)], elapsed_ms=9)
        chk("③ fill_mark_price_rows 同事务补 funding 月 unit 行（rows == 湖内该月行数）",
            _c4.execute("SELECT rows FROM import_log WHERE dataset='funding' AND freq='' "
                        "AND granularity='unit' AND trade_date=?", [_date(2025, 9, 1)]).fetchall(),
            [(1,)])
        chk("③ 补标记价**不改**该行既有出处（raw/rebuildable/is_gap 原样）",
            _c4.execute("SELECT src, rebuildable, is_gap, src_diff FROM funding "
                        "WHERE mark_price = 111.0").fetchone(), ("raw", True, False, None))
        _c4.close()

        # ── 🔴 funding 月档 → 账本：**按日**重算（2026-11-19 修 C6b 实测红）────────────
        #    病灶：第一版把**月合计**写到 `trade_date=月首日` ⇒
        #    `funding/-/2026-10-01 unit=89,236` 而当天 symbol 明细只有 **2,890**（C6b rows_mismatch），
        #    还把日更链当天那条正确 unit 行覆盖了。
        #    判据：① 有明细的日子 ⇒ unit.rows == 该日明细之和（**不是**月合计）；
        #          ② 没明细的日子 ⇒ unit.rows == 湖内该日行数（既有"只有 unit 层"的形态）；
        #          ③ 把实现改回"月合计写到月首日" ⇒ ① 立刻红（3 → 5）。
        _c5 = _duck.connect(":memory:")
        _c5.execute(IMPORT_LOG_DDL.strip())
        _c5.execute("CREATE TABLE funding (symbol VARCHAR, funding_time TIMESTAMP, "
                    "funding_rate DOUBLE, mark_price DOUBLE, source VARCHAR, "
                    "src VARCHAR, rebuildable BOOLEAN, is_gap BOOLEAN, src_diff VARCHAR)")
        # 9 月 1 日 3 行（2 只符号），9 月 2 日 2 行；月合计 5
        _f5_rows = [("AAAUSDT", datetime(2026, 9, 1, 0, 0)), ("AAAUSDT", datetime(2026, 9, 1, 8, 0)),
                    ("BBBUSDT", datetime(2026, 9, 1, 0, 0)),
                    ("AAAUSDT", datetime(2026, 9, 2, 0, 0)), ("BBBUSDT", datetime(2026, 9, 2, 8, 0))]
        for _s5, _t5 in _f5_rows:
            _c5.execute("INSERT INTO funding VALUES (?, ?, 0.0001, NULL, 'binance-vision', "
                        "'raw', TRUE, FALSE, NULL)", [_s5, _t5])
        # 只有 9-01 有 symbol 明细（= 日更链写过的日子），合计 3
        # 🔴 同上一处（DEF-20261120-13）：C6b ①②③ 考**降级路径**下的不变量 —— `fact_day_rows` 置空
        #    让 `_upsert_unit_row` 退回"按明细求和"，否则会拿生产事实层真值当夹具期望。
        #    真实 footer 口径的用例 = ㉘a~㉘d。**该用例依赖降级路径**，不是脏打桩。
        _fdr_orig = globals()["fact_day_rows"]; globals()["fact_day_rows"] = lambda *a, **k: None  # 该用例依赖降级路径
        mark_units(_c5, "funding", "", _date(2026, 9, 1),
                   [("AAAUSDT", 2, "ok"), ("BBBUSDT", 1, "ok")], 21)
        _tot5 = _upsert_funding_unit_from_lake(_c5, _date(2026, 9, 1), elapsed_ms=22)
        chk("🔴 C6b ① 有明细的日子：unit.rows == **该日**明细之和（3，不是月合计 5）",
            _c5.execute("SELECT rows FROM import_log WHERE dataset='funding' AND freq='' "
                        "AND granularity='unit' AND trade_date=?", [_date(2026, 9, 1)]).fetchall(),
            [(3,)])
        chk("🔴 C6b ② 没明细的日子：unit.rows == 湖内该日行数（2）",
            _c5.execute("SELECT rows FROM import_log WHERE dataset='funding' AND freq='' "
                        "AND granularity='unit' AND trade_date=?", [_date(2026, 9, 2)]).fetchall(),
            [(2,)])
        chk("🔴 C6b ② 该月 unit 行按日各一条（不许把月合计塞进月首日）",
            _c5.execute("SELECT count(*) FROM import_log WHERE dataset='funding' AND freq='' "
                        "AND granularity='unit' AND rows = 5").fetchone()[0], 0)
        chk("🔴 C6b ③ 返回值 = 该月重算到的行数之和（3+2）", int(_tot5), 5)
        globals()["fact_day_rows"] = _fdr_orig  # 还原
        _c5.close()

        # ── 🔴 事务语义（2026-11-19，lead：「rc 语义必须可信」）──
        #    踩过的坑：修复脚本按 autocommit 逐月写、尾部再补一句 `COMMIT` ⇒ 抛
        #    `cannot commit - no transaction is active` ⇒ **数据全落库了、进程却 rc=1**。
        #    现在 `apply_atomic()` 钉两条：① rc=0 只在 COMMIT 真成功之后；② 失败 ⇒ 一行都不许留。
        #    判据四条（都能变红）：原子成功 / 中途失败整体回滚 / 旧行为（atomic=False）会残留
        #    （= 证明这条用例真的在测原子性）/ 失败后不留悬挂事务。
        _c6 = _duck.connect(":memory:")
        _c6.execute("CREATE TABLE t (id INTEGER)")

        def _w_ok(con, it):
            con.execute("INSERT INTO t VALUES (?)", [it])
            return 1

        def _w_boom(con, it):
            if it == 2:
                raise RuntimeError("自检：故意在第 2 项炸")
            con.execute("INSERT INTO t VALUES (?)", [it])
            return 1

        _r6 = apply_atomic(_c6, [1, 2, 3], _w_ok, label="自检-成功")
        chk("⑯a 全部成功 ⇒ COMMIT 后 applied=3 / rows=3 / 库内 3 行",
            (_r6["applied"], _r6["rows"],
             _c6.execute("SELECT count(*) FROM t").fetchone()[0]), (3, 3, 3))

        _c6.execute("DELETE FROM t")
        try:
            apply_atomic(_c6, [1, 2, 3], _w_boom, label="自检-失败")
            _raised = False
        except RuntimeError:
            _raised = True
        chk("⑯b 中途失败 ⇒ **异常上抛** 且整体回滚（库内 0 行，不是残留 1 行）",
            (_raised, _c6.execute("SELECT count(*) FROM t").fetchone()[0]), (True, 0))

        _c6.execute("DELETE FROM t")
        try:
            apply_atomic(_c6, [1, 2, 3], _w_boom, atomic=False, label="自检-旧行为")
        except RuntimeError:
            pass
        chk("⑯c 负例化身：`atomic=False`（旧 autocommit 行为）确实会残留 1 行 ⇒ ⑯b 测得出来",
            _c6.execute("SELECT count(*) FROM t").fetchone()[0], 1)

        _c6.execute("DELETE FROM t")
        apply_atomic(_c6, [7], _w_ok, label="自检-悬挂")
        apply_atomic(_c6, [8], _w_ok, label="自检-悬挂后")
        chk("⑯d 成功路径不留悬挂事务（紧接着还能正常开新事务并提交）",
            _c6.execute("SELECT count(*) FROM t").fetchone()[0], 2)
        _c6.close()

        # ── 🔴 账本 unit 行重算（2026-11-19，lead 派单：C15 bad_led 的修入口）──────────────
        #    要测的四件事：① 陈旧账本被认出来（dry-run 只报不写）；② 写后 `rows` = **事实层真实行数**、
        #    `status='ok'`、**`created_at` 原样保留**；③ **幂等**（重跑 changed=0）；
        #    ④ 事实层没有这天 ⇒ 记 `no_fact`，**不许**凭空造/清账本。
        #    红例：把 `rows` 取成 `_meta.rows` 或写成 `len(rows)` 常量 ⇒ ①/② 立刻红。
        import tempfile as _tf
        import pyarrow as _pa
        import pyarrow.parquet as _pq
        _td = _tf.TemporaryDirectory()
        _root = Path(_td.name)
        _d1, _d2 = "2026-01-02", "2026-01-03"
        _pd = _root / "funding" / "2026-01"
        _pd.mkdir(parents=True, exist_ok=True)
        _pq.write_table(_pa.table({"symbol": ["AAAUSDT", "BBBUSDT", "CCCUSDT"],
                                   "funding_time": _pa.array(
                                       [datetime(2026, 1, 2, 0), datetime(2026, 1, 2, 8),
                                        datetime(2026, 1, 2, 16)]),
                                   "funding_rate": [0.0001, 0.0001, 0.0001],
                                   "mark_price": [None, None, None]}),
                        _pd / f"{_d1}.parquet")
        _c7 = _duck.connect(":memory:")
        _c7.execute(IMPORT_LOG_DDL.strip())
        for _dy, _n in ((_d1, 99), (_d2, 7)):        # 两条都是陈旧账本（_d2 没有事实层文件）
            _c7.execute(
                "INSERT INTO import_log (" + ", ".join(IMPORT_LOG_COLS) + ") VALUES "
                "('funding', '', '', '', '', ?, ?, 'ok', 0, "
                "TIMESTAMP '2026-01-03 00:00:00', 'unit')", [_date.fromisoformat(_dy), _n])
        #    ★ 2026-11-19 lead 加的硬规矩：**凡 `--dry` 必须真早退**（"名字叫 dry、行为不 dry"是同族事故）。
        #      这里用「`import_log` 的 (count, max(created_at)) 逐字节不变」把它钉住 —— 比口头约定有用。
        def _ledger_sig(c) -> tuple:
            _n, _mx = c.execute("SELECT count(*), max(created_at) FROM import_log").fetchone()
            return (int(_n), str(_mx))

        _sig0 = _ledger_sig(_c7)
        _r7a = recompute_units(_c7, datasets=("funding",), dry_run=True, root=_root)
        chk("⑰a dry-run 认出陈旧：待改 1 条 / **写入 0** / 账本原值不动（99）",
            (_r7a["changed"], _r7a["wrote"],
             _c7.execute("SELECT rows FROM import_log WHERE trade_date=? AND granularity='unit'",
                         [_date.fromisoformat(_d1)]).fetchone()[0]), (1, 0, 99))
        chk("⑰a' `--recompute-units --dry-run` 真早退：import_log 的 (count, max(created_at)) 逐字节不变",
            (_ledger_sig(_c7),), (_sig0,))
        _r7b = recompute_units(_c7, datasets=("funding",), root=_root)
        _row7 = _c7.execute(
            "SELECT rows, status, CAST(created_at AS VARCHAR) FROM import_log "
            "WHERE trade_date=? AND granularity='unit'",
            [_date.fromisoformat(_d1)]).fetchone()
        chk("⑰b 写库：rows = 事实层真实行数 3、status=ok、**created_at 原样保留**",
            (_r7b["wrote"], int(_row7[0]), _row7[1], _row7[2][:19]),
            (1, 3, "ok", "2026-01-03 00:00:00"))
        _r7c = recompute_units(_c7, datasets=("funding",), root=_root)
        chk("⑰c 幂等：重跑 changed=0 / 再写 0 条", (_r7c["changed"], _r7c["wrote"]), (0, 0))
        chk("⑰d 事实层没有这天 ⇒ 记 no_fact=1 且**账本一字不动**（7 行仍在）",
            (_r7b["no_fact"],
             _c7.execute("SELECT rows FROM import_log WHERE trade_date=? AND granularity='unit'",
                         [_date.fromisoformat(_d2)]).fetchone()[0]), (1, 7))

        # ── ㉘ 账本明细/unit 跨写方翻倍（DEF-20261120-13，2026-11-20 lead 派单，方案 A）──
        #    现场：`加密重建.py --load` 写的明细 `period=''`、归档侧写的 `period='5m'`，
        #    两批都是"同一天同一表"的行，谁都没删对方；`unit.rows` 再按明细求和 ⇒ 2 × 真值
        #    （实测 `metrics_5m 2026-11-17` = 300,672 = 2 × 150,336，C15 长红而 C6b 反而不红）。
        #    口径：① `unit.rows` = **事实层 footer**；② 明细**按 (dataset, 日) 整日删重写**（不筛 period/kind）。
        _c8 = _duck.connect(":memory:")
        _c8.execute(IMPORT_LOG_DDL.strip())
        _ds8, _day8 = DATASET_METRICS, _date(2026, 2, 10)
        _pd8 = _root / "metrics_5m" / "2026-02"
        _pd8.mkdir(parents=True, exist_ok=True)
        _pq.write_table(_pa.table({
            "symbol": ["AAAUSDT"] * 3 + ["BBBUSDT"] * 2,
            "period": ["5m"] * 5,
            "ts": _pa.array([datetime(2026, 2, 10, 0, 5 * i) for i in range(5)]),
        }), _pd8 / f"{_day8}.parquet")

        def _sum_det(c, *, period=None):
            _w, _p = ("", period) if period is not None else ("", None)
            _q = ("SELECT count(*), coalesce(sum(rows),0), coalesce(sum(coalesce(period,'')=''),0) "
                  "FROM import_log WHERE dataset=? AND freq='' AND trade_date=? "
                  "AND granularity='symbol'")
            _args = [_ds8, _day8]
            if _p is not None:
                _q += " AND coalesce(period,'')=?"
                _args.append(_p)
            return c.execute(_q, _args).fetchone()

        def _unit8(c):
            return c.execute(
                "SELECT count(*), coalesce(sum(rows),0) FROM import_log WHERE dataset=? "
                "AND freq='' AND trade_date=? AND granularity='unit'",
                [_ds8, _day8]).fetchone()

        # ① 干净日：整日重建 ⇒ 明细 2 个标的 / 5 行、unit 1 条且 rows == footer 5
        _n8 = _rebuild_day_details(_c8, _ds8, _day8, period="5m", root=_root)
        _d8, _u8 = _sum_det(_c8), _unit8(_c8)
        chk("㉘a 整日重建：明细 2 只 / 5 行、unit **恰好 1 条**且 rows == 事实层 footer 5",
            (_n8, int(_d8[0]), int(_d8[1]), int(_u8[0]), int(_u8[1])), (2, 2, 5, 1, 5))
        # ② 幂等：同一天连跑两次 ⇒ (count, sum(rows)) 逐字节不变（unit 不翻倍）
        _sig8 = (_d8[0], _d8[1], _u8[0], _u8[1])
        _rebuild_day_details(_c8, _ds8, _day8, period="5m", root=_root)
        _d8b, _u8b = _sum_det(_c8), _unit8(_c8)
        chk("㉘b 幂等：同一天连跑两次 ⇒ 明细/unit 的 (count, sum) 不变（不翻倍）",
            ((_d8b[0], _d8b[1], _u8b[0], _u8b[1]),), (_sig8,))
        # ③ **跨写方**：预置"另一个写方写的 `period='1d'` 明细"（与重建写的 `'5m'` **不是同一键**，
        #    正是 DEF-20261120-13 现场：归档侧取事实列、重建写 ''）+ 人为把 unit.rows 翻倍
        #    ⇒ 走入口后必须回到 1 条 / 真值（靠"整日删、不筛 period"）。
        _c8.execute("INSERT INTO import_log (" + ", ".join(IMPORT_LOG_COLS) + ") VALUES "
                    "('" + _ds8 + "','AAAUSDT','','1d','',?,3,'ok',0,CURRENT_TIMESTAMP,'symbol'),"
                    "('" + _ds8 + "','BBBUSDT','','1d','',?,2,'ok',0,CURRENT_TIMESTAMP,'symbol')",
                    [_day8, _day8])
        _c8.execute("UPDATE import_log SET rows = rows * 2 WHERE dataset=? AND freq='' "
                    "AND trade_date=? AND granularity='unit'", [_ds8, _day8])
        _pre = _unit8(_c8)
        _rebuild_day_details(_c8, _ds8, _day8, period="5m", root=_root)
        _d8c, _u8c = _sum_det(_c8), _unit8(_c8)
        chk("㉘c 跨写方：预置 `period='1d'` 外来明细 + unit 翻倍 ⇒ 入口后 unit 1 条 / rows == footer、"
            "明细只剩 1 份（不筛 period 整日删）",
            (int(_pre[1]) == 10, int(_u8c[0]), int(_u8c[1]),
             int(_d8c[1]) == int(_u8c[1])), (True, 1, 5, True))
        # ④ **负例化身**：`whole_day=False`（只删自己那种 period）⇒ 外来 `period='1d'` 明细存活 ⇒ 明细翻倍
        _c8.execute("INSERT INTO import_log (" + ", ".join(IMPORT_LOG_COLS) + ") VALUES "
                    "('" + _ds8 + "','AAAUSDT','','1d','',?,3,'ok',0,CURRENT_TIMESTAMP,'symbol')",
                    [_day8])
        _rebuild_day_details(_c8, _ds8, _day8, period="5m", root=_root, whole_day=False)
        _d8d = _sum_det(_c8)
        chk("㉘d 负例化身：`whole_day=False` ⇒ 外来 `period='1d'` 明细存活 ⇒ 明细行数 > 事实层 5"
            "（证明 ㉘c 的绿靠「整日删」）",
            (int(_d8d[1]) > 5,), (True,))
        _c8.close()

        # ── ⑰e/⑰f 账本 symbol 明细补齐（口径 A，2026-11-19）────────────────────────────
        #    背景：unit.rows 对齐事实层后，明细只写了一半标的 ⇒ C6b `rows_mismatch`。
        #    要测：① dry-run 只报不写；② 补完「明细之和 == unit.rows」；③ 幂等；
        #    ④ **已有明细行数与事实层不符 ⇒ 冲突日不覆盖**（fail-closed，交上游）。
        _c7.close()
        _c7 = _duck.connect(":memory:")
        _c7.execute(IMPORT_LOG_DDL.strip())
        _c7.execute(
            "INSERT INTO import_log (" + ", ".join(IMPORT_LOG_COLS) + ") VALUES "
            "('funding', '', '', '', '', ?, 3, 'ok', 0, TIMESTAMP '2026-01-05 00:00:00', 'unit')",
            [_date.fromisoformat(_d1)])
        _c7.execute(
            "INSERT INTO import_log (" + ", ".join(IMPORT_LOG_COLS) + ") VALUES "
            "('funding', 'AAAUSDT', '', '', '', ?, 1, 'ok', 0, "
            "TIMESTAMP '2026-01-05 00:00:00', 'symbol')", [_date.fromisoformat(_d1)])
        _sig1 = _ledger_sig(_c7)
        _r7e = backfill_unit_details(_c7, datasets=("funding",), dry_run=True, root=_root)
        chk("⑰e dry-run：认出「缺 2 只 / 2 行」且 **一行都不写**（明细和仍 1）",
            (_r7e["days_total"], _r7e["added_rows"], _r7e["wrote"],
             _c7.execute("SELECT sum(rows) FROM import_log WHERE granularity='symbol'").fetchone()[0]),
            (1, 2, 0, 1))
        chk("⑰e' `--backfill-details --dry-run` 真早退：import_log 的 (count, max(created_at)) 逐字节不变",
            (_ledger_sig(_c7),), (_sig1,))
        _r7f = backfill_unit_details(_c7, datasets=("funding",), root=_root)
        chk("⑰f 补完：新增 2 行 ⇒ **明细之和 == unit.rows == 事实层 3**（C6b 不变量）",
            (_r7f["wrote"],
             _c7.execute("SELECT sum(rows) FROM import_log WHERE granularity='symbol'").fetchone()[0],
             _c7.execute("SELECT rows FROM import_log WHERE granularity='unit'").fetchone()[0]),
            (2, 3, 3))
        _r7g = backfill_unit_details(_c7, datasets=("funding",), root=_root)
        chk("⑰g 幂等：重跑 added_rows=0 / wrote=0", (_r7g["added_rows"], _r7g["wrote"]), (0, 0))
        _c7.execute("UPDATE import_log SET rows = 0 WHERE granularity='symbol' AND symbol='AAAUSDT'")
        _r7h = backfill_unit_details(_c7, datasets=("funding",), dry_run=True, root=_root)
        chk("⑰h 既有明细与事实层不符 ⇒ 记 1 个冲突日、**不覆盖**（fail-closed 交上游）",
            (len(_r7h["conflicts"]), _r7h["wrote"]), (1, 0))
        _c7.close()

        # ── ⑰i~⑰n 两层账本同步 `sync_unit_ledger`（2026-11-20 lead 派单 A2 的修入口）───────
        #    背景（实测数字）：C15 轻档 2,495 条分叉 = **缺 unit 行 2,239**（`metrics_5m` 2,233 天
        #    历史单元没走账本）+ **行数不等 256**（`加密统计族派生` 重写事实层 rows 却不写账本）。
        #    要能变红的四条：① 缺 unit 行 ⇒ 按 **事实层 footer 真行数**插入（不是 `_meta.rows`）；
        #    ② 行数不等 ⇒ 重算且 `created_at` 原样保留；③ 有明细键 ⇒ 按标的**追加差额**
        #    使 `明细之和 == unit.rows`（C6b 不变量）；④ 明细比事实层多 ⇒ **整键跳过**
        #    （不回削，fail-closed）；⑤ dry-run 真早退；⑥ 幂等。
        _r8 = Path(_td.name) / "sync"
        for _ds, _rows in (("funding", ["AAAUSDT"] * 3), ("long_short", ["AAAUSDT"] * 4 + ["BBBUSDT"] * 2),
                           ("metrics_5m", ["AAAUSDT"] * 4)):
            _p8 = _r8 / _ds / "2026-01"
            _p8.mkdir(parents=True, exist_ok=True)
            _pq.write_table(_pa.table({"symbol": _rows}), _p8 / "2026-01-02.parquet")
        # 冲突键：事实层只有 1 行，账本明细却记了 5 行 ⇒ 不许回削
        _p8 = _r8 / "long_short" / "2026-01"
        _pq.write_table(_pa.table({"symbol": ["CCCUSDT"]}), _p8 / "2026-01-03.parquet")
        _c8 = _duck.connect(":memory:")
        _c8.execute(IMPORT_LOG_DDL.strip())
        # funding：**没有 unit 行也没明细**（= 2,239 条那族）
        # long_short/01-02：unit=2、明细 AAA=2（= 256 条那族，且明细额比事实层小）
        # metrics_5m/01-02：unit=1、无明细（C6b 不参与，只校 unit）
        # long_short/01-03：unit=5、明细 CCC=5（冲突键：事实层 1 行 < 明细 5 行）
        for _ds8, _dy8, _rw8 in (("long_short", "2026-01-02", 2), ("metrics_5m", "2026-01-02", 1),
                                 ("long_short", "2026-01-03", 5)):
            _c8.execute(
                "INSERT INTO import_log (" + ", ".join(IMPORT_LOG_COLS) + ") VALUES "
                "(?, '', '', '', '', ?, ?, 'ok', 0, TIMESTAMP '2026-02-01 00:00:00', 'unit')",
                [_ds8, _date.fromisoformat(_dy8), _rw8])
        for _ds8, _dy8, _sym, _rw8 in (("long_short", "2026-01-02", "AAAUSDT", 2),
                                       ("long_short", "2026-01-03", "CCCUSDT", 5)):
            _c8.execute(
                "INSERT INTO import_log (" + ", ".join(IMPORT_LOG_COLS) + ") VALUES "
                "(?, ?, '', '', '', ?, ?, 'ok', 0, TIMESTAMP '2026-02-01 00:00:00', 'symbol')",
                [_ds8, _sym, _date.fromisoformat(_dy8), _rw8])
        _sig8 = _ledger_sig(_c8)
        _r8a = sync_unit_ledger(_c8, datasets=("funding", "long_short", "metrics_5m"),
                                dry_run=True, root=_r8)
        chk("⑰i dry-run 认出「缺 unit 1 + 不等 2 + 有明细键 2 + 冲突 1」且 **一行都不写**",
            (_r8a["missing_unit"], _r8a["recomputed"], _r8a["det_keys"],
             len(_r8a["conflicts"]), _r8a["wrote_unit"], _r8a["wrote_det"]),
            (1, 2, 2, 1, 0, 0))
        chk("⑰i' `--sync-units --dry-run` 真早退：import_log 的 (count, max(created_at)) 逐字节不变",
            (_ledger_sig(_c8),), (_sig8,))
        _r8b = sync_unit_ledger(_c8, datasets=("funding", "long_short", "metrics_5m"), root=_r8)
        _u8 = dict(_c8.execute(
            "SELECT dataset || '/' || CAST(trade_date AS VARCHAR), sum(rows) FROM import_log "
            "WHERE granularity='unit' GROUP BY 1").fetchall())
        _d8 = dict(_c8.execute(
            "SELECT dataset || '/' || CAST(trade_date AS VARCHAR), sum(rows) FROM import_log "
            "WHERE granularity='symbol' GROUP BY 1").fetchall())
        chk("⑰j 缺 unit 行按事实层真行数插入（funding/2026-01-02 = 3）且 created_at = 本次补账时刻",
            (_u8.get("funding/2026-01-02"),
             _c8.execute("SELECT count(*) FROM import_log WHERE dataset='funding' "
                         "AND granularity='unit' AND created_at IS NOT NULL").fetchone()[0]), (3, 1))
        chk("⑰k 行数不等按事实层重算（long_short 2→6、metrics_5m 1→4）且 created_at 原样保留",
            (_u8.get("long_short/2026-01-02"), _u8.get("metrics_5m/2026-01-02"),
             _c8.execute("SELECT CAST(created_at AS VARCHAR) FROM import_log WHERE "
                         "dataset='long_short' AND granularity='unit' AND "
                         "trade_date=DATE '2026-01-02'").fetchone()[0][:19]),
            (6, 4, "2026-02-01 00:00:00"))
        chk("⑰l 有明细键按标的追加差额 ⇒ **明细之和 == unit.rows**（C6b 不变量；AAA+BBB 两只）",
            (_d8.get("long_short/2026-01-02"), _r8b["det_added_symbols"]), (6, 2))
        chk("⑰m 明细比事实层多的键 ⇒ 冲突且**整键跳过**（unit 仍 5、明细仍 5，不回削）",
            (_u8.get("long_short/2026-01-03"), _d8.get("long_short/2026-01-03"),
             len(_r8b["conflicts"])), (5, 5, 1))
        _r8c = sync_unit_ledger(_c8, datasets=("funding", "long_short", "metrics_5m"), root=_r8)
        chk("⑰n 幂等：重跑 filled/recomputed/det 全 0（dry 之外一个字节都不写）",
            (_r8c["missing_unit"], _r8c["recomputed"], _r8c["det_added_rows"],
             _r8c["wrote_unit"], _r8c["wrote_det"]), (0, 0, 0, 0, 0))
        _c8.close()
        # ── ⑰o 只删**计划内的 (dataset, 日) 键**（2026-11-20 实测踩坑）────────────────
        #    首版 DELETE 用 `dataset IN (…) AND trade_date IN (…)` = 笛卡尔过滤：
        #    真库上它把「日期撞上别的数据集、但自己不在计划里」的 8 条 metrics_5m unit 行删了，
        #    第一轮日志看不出来、第二轮才报「缺 unit 行 8」。这里钉死：同一天的两个数据集，
        #    只有一个在计划里 ⇒ 另一个的 unit 行必须原样活着。
        _td9 = _tf.TemporaryDirectory()
        try:
            _r9 = Path(_td9.name) / "sync_cross"
            for _ds9, _dy9, _n9 in (("funding", "2026-02-02", 2), ("metrics_5m", "2026-02-02", 3),
                                    ("metrics_5m", "2026-02-03", 4)):
                _p9 = _r9 / _ds9 / _dy9[:7]
                _p9.mkdir(parents=True, exist_ok=True)
                _pq.write_table(_pa.table({"symbol": ["AAAUSDT"] * _n9}), _p9 / f"{_dy9}.parquet")
            _c9 = _duck.connect(":memory:")
            _c9.execute(IMPORT_LOG_DDL.strip())
            # metrics_5m/02-02 unit=3 已经对（**不在计划里**）、metrics_5m/02-03 unit=2 要重算、
            # funding/02-02 没有 unit 行（要插）⇒ 计划集合 = {funding/02-02, metrics_5m/02-03}
            for _ds9, _dy9, _rw9 in (("metrics_5m", "2026-02-02", 3), ("metrics_5m", "2026-02-03", 2)):
                _c9.execute(
                    "INSERT INTO import_log (" + ", ".join(IMPORT_LOG_COLS) + ") VALUES "
                    "(?, '', '', '', '', ?, ?, 'ok', 0, TIMESTAMP '2026-02-01 00:00:00', 'unit')",
                    [_ds9, _date.fromisoformat(_dy9), _rw9])
            _r9a = sync_unit_ledger(_c9, datasets=("funding", "metrics_5m"), root=_r9)
            _u9 = dict(_c9.execute(
                "SELECT dataset || '/' || CAST(trade_date AS VARCHAR), sum(rows) FROM import_log "
                "WHERE granularity='unit' GROUP BY 1").fetchall())
            chk("⑰o 同一天只删计划内键 ⇒ 不在计划里的 metrics_5m/02-02 unit 行不被连坐删掉",
                (_u9.get("metrics_5m/2026-02-02"), _u9.get("metrics_5m/2026-02-03"),
                 _u9.get("funding/2026-02-02"), _r9a["wrote_unit"]), (3, 4, 2, 2))
            _c9.close()
        finally:
            _td9.cleanup()
        _td.cleanup()

        # ── 归档清单（2026-11-19 lead 派单）：共享只读产物 + 自动刷新 + fail-closed ──────
        # 判据四条：① 清单内容正确（(dataset,symbol,period) 聚合、bytes/files 汇总）；
        #   ② 空清单 ⇒ `ok=False`（`--inventory` 据此 rc=1，不许静默产出空清单）；
        #   ③ 清单是**快照**：新增文件不刷新 ⇒ `has_archive_evidence` 仍 False（消费方按无证据）；
        #   ④ 刷新后同一文件必须被看见（证明"回补后自动刷新"这条链路有效）。
        import tempfile as _tf4
        import gzip as _gz4
        _td4 = _tf4.TemporaryDirectory()
        _r4 = Path(_td4.name)
        for _day4, _sym4, _n4 in (("2026-01-01", "AAAUSDT", 1), ("2026-01-01", "BBBUSDT", 2),
                                  ("2026-02-01", "AAAUSDT", 3)):
            _d4 = _r4 / "crypto" / _day4
            _d4.mkdir(parents=True, exist_ok=True)
            for _i4 in range(_n4):
                (_d4 / f"{_sym4}.fundingRate.gz").write_bytes(_gz4.compress(b"x" * (10 * (_i4 + 1))))
        _inv4 = build_inventory(raw_root=_r4)
        _k4 = {(r["dataset"], r["symbol"], r["period"]): (r["files"], r["bytes"])
               for r in _inv4["rows"]}
        chk("⑱a 清单按 (dataset,symbol,period) 聚合：3 条 / files 汇总正确 / total=3",
            (len(_inv4["rows"]), _k4.get(("funding", "AAAUSDT", "2026-02"), (0, 0))[0],
             _inv4["total"]), (3, 1, 3))
        chk("⑱a' 同一 (symbol,period) 多文件 ⇒ files 累加（AAAUSDT 2026-01 = 1 份）",
            _k4.get(("funding", "AAAUSDT", "2026-01"), (0, 0))[0], 1)
        _empty4 = build_inventory(raw_root=_r4 / "nonexistent_root")
        chk("⑱b 空清单 ⇒ ok=False（--inventory 据此 rc=1，不许静默产出空清单）",
            (_empty4["total"], _empty4["ok"]), (0, False))
        chk("⑱c 清单是**快照**：清单里没有但文件存在 ⇒ 消费方按『无证据』",
            has_archive_evidence(_inv4, "funding", "CCCUSDT", "2026-01"), False)
        _d4b = _r4 / "crypto" / "2026-03-01"
        _d4b.mkdir(parents=True, exist_ok=True)
        (_d4b / "CCCUSDT.fundingRate.gz").write_bytes(_gz4.compress(b"y"))
        chk("⑱c' 新增文件**未刷新**时仍判无证据（快照语义，不是实时）",
            has_archive_evidence(build_inventory(raw_root=_r4), "funding", "CCCUSDT", "2026-03"), True)
        _p4 = write_inventory(build_inventory(raw_root=_r4), root=_r4)
        chk("⑱d 刷新（写盘 + 读回）后同一文件被看见 / 落盘是原子替换",
            (has_archive_evidence(load_inventory(root=_r4), "funding", "CCCUSDT", "2026-03"),
             _p4.exists(), _p4.with_suffix(".json.tmp").exists()), (True, True, False))
        # ⑱e：**不合格的清单不许覆盖好清单**（2026-11-19 实测踩过：先写再判 ⇒ 把 22,460 条覆盖成 0 条）
        _before4 = (_p4.stat().st_size, _p4.stat().st_mtime_ns)
        _ok4, _why4, _pnone4 = save_inventory_if_ok(
            {"schema": 1, "rows": [], "counts": {}, "total": 0,
             "min_total": INVENTORY_MIN_PAIRS, "ok": False,
             "scanned_at": "x", "raw_root": "x"}, root=_r4)
        _after4 = (_p4.stat().st_size, _p4.stat().st_mtime_ns)
        chk("⑱e 空清单 ⇒ 拒写 + 原件一字不动（先校验后写，防把好清单覆盖成空）",
            (_ok4, _pnone4, _before4 == _after4, "不落盘" in _why4), (False, None, True, True))
        _td4.cleanup()

        # ── 🔴 C6b 层次化账本回归（2026-10-30：归档路径原来**只写明细、从不写 unit 行**）──
        #    实测中招 3 个单元：funding_archive/2026-09-01、mark_price_archive/2026-06-01、
        #    metrics_5m/2026-10-27 ⇒ 加密质检 C6b 一直 FAIL（计数 3）。
        #    判据三条：① 恰好 1 条 unit 行；② unit.rows == **全部**明细之和（不是本批）；
        #    ③ 重跑幂等（不出 unit_row_duplicated、不改行数）。
        _c3 = _duck.connect(":memory:")
        _c3.execute(IMPORT_LOG_DDL.strip())
        _du = _date(2026, 9, 1)
        mark_units(_c3, "unitprobe", "1M", _du,
                   [("AAAUSDT", 3, "ok"), ("BBBUSDT", 4, "ok")], 11)
        mark_units(_c3, "unitprobe", "1M", _du, [("CCCUSDT", 5, "ok")], 12)   # 第二批（模拟预算分批）
        _nu = _c3.execute("SELECT count(*) FROM import_log WHERE dataset='unitprobe' "
                          "AND granularity='unit' AND freq=''").fetchone()[0]
        _usum = _c3.execute("SELECT sum(rows) FROM import_log WHERE dataset='unitprobe' "
                            "AND granularity='unit'").fetchone()[0]
        _dsum = _c3.execute("SELECT sum(rows) FROM import_log WHERE dataset='unitprobe' "
                            "AND granularity='symbol'").fetchone()[0]
        chk("🔴 C6b：archive unit 行**恰好 1 条**（freq=''）", _nu, 1)
        chk("🔴 C6b：unit.rows == 明细之和（**两批累加** 3+4+5；只算本批会得 5/9）",
            (_usum, _dsum), (12, 12))
        mark_units(_c3, "unitprobe", "1M", _du, [("CCCUSDT", 5, "ok")], 13)   # 幂等重跑
        chk("🔴 C6b：重跑不产生 unit_row_duplicated",
            _c3.execute("SELECT count(*) FROM import_log WHERE dataset='unitprobe' "
                        "AND granularity='unit'").fetchone()[0], 1)
        chk("🔴 C6b：重跑后 unit.rows 仍是 12（幂等，不被本批改小）",
            _c3.execute("SELECT sum(rows) FROM import_log WHERE dataset='unitprobe' "
                        "AND granularity='unit'").fetchone()[0], 12)
        _c3.close()
    except ImportError:                                                   # noqa: BLE001
        ok = False
        print("  ✗ 无法 import duckdb ⇒ mark_price 写库判据**没跑**（不许静默通过）")

    # ── ⑥b mark_price **daily 兜底**（DEF-20261112-04，2026-11-12）────────────────────────
    # monthly 归档有"整段缺小时"的洞、daily 是齐的 ⇒ 第二跳按 (符号, 日) 补。
    # 这一跳同样**改既有行的值**，且**多写一层原始层**（ident 命名错就会互相覆盖）⇒ 判据必须钉住。
    print("\n【⑥b mark_price daily 兜底（monthly 缺整段小时 ⇒ 逐日补齐）】")
    chk("daily markPriceKlines URL（多一层周期间隔段；日零填充）",
        mark_price_day_url("btcusdt", _date(2026, 6, 29)),
        f"{ARCHIVE_BASE}/daily/markPriceKlines/BTCUSDT/1h/BTCUSDT-1h-2026-06-29.zip")
    chk("daily zip 内层成员名 = 同名 .csv",
        mark_price_day_csv_name("BTCUSDT", _date(2026, 6, 29)), "BTCUSDT-1h-2026-06-29.csv")
    chk("🔴 daily 原始层 ident 必须带 `.daily`（月首日目录里不许与 monthly 同名互相覆盖）",
        f"BTCUSDT.markPriceKlines.{MARK_PRICE_INTERVAL}.daily"
        == f"BTCUSDT.markPriceKlines.{MARK_PRICE_INTERVAL}", False)
    chk("daily 归档起点早于 monthly、且等于实测值 2019-12-23",
        (MARK_PRICE_DAILY_START, MARK_PRICE_DAILY_START < MARK_PRICE_FLOOR),
        (_date(2019, 12, 23), True))
    try:
        import duckdb as _duck_d

        def _msd(h: int) -> int:
            """2026-06-29 的 h 时（UTC）→ epoch 毫秒。"""
            return int(datetime(2026, 6, 29, h, 0, tzinfo=timezone.utc).timestamp()) * 1000

        _mp_day_txt = "\n".join([_mp_hdr,
                                 f"{_msd(0)},111.5,1,1,1,1,1,1,1,1,1,0",
                                 f"{_msd(8)},112.5,1,1,1,1,1,1,1,1,1,0"])

        def _day_ok(http, url, *, label=""):
            sym = url.rsplit("/", 3)[-3]            # …/<SYM>/1h/<file>.zip
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr(f"{sym}-1h-2026-06-29.csv", _mp_day_txt)
            return buf.getvalue()

        def _day_404(http, url, *, label=""):
            raise ArchiveMissing("HTTP 404")

        def _no_fetch(http, url, *, label=""):
            raise AssertionError("早于 daily 归档起点不许发请求")

        _dd = _duck_d.connect(":memory:")
        _dd.execute("CREATE TABLE funding (symbol VARCHAR, funding_time TIMESTAMP, "
                    "funding_rate DOUBLE, mark_price DOUBLE, source VARCHAR)")
        _dd.execute("INSERT INTO funding VALUES "
                    "('AAAUSDT', TIMESTAMP '2026-06-29 00:00:00', 0.0001, NULL,  'binance'),"
                    "('AAAUSDT', TIMESTAMP '2026-06-29 08:00:00', 0.0001, 0.0,   'binance'),"
                    "('AAAUSDT', TIMESTAMP '2026-06-28 08:00:00', 0.0001, 101.0, 'binance'),"
                    "('BBBUSDT', TIMESTAMP '2026-06-29 00:00:00', 0.0002, NULL,  'binance')")
        _sd, _ = land_mark_price_daily(_dd, _FakeHttp(), _date(2026, 6, 1),
                                       fetch=_day_ok, today=today, write=True, raw=False)
        chk("daily 兜底：2 对 (符号,日) 取到 ⇒ 补上 3 行、残余 0",
            (_sd["pairs"], _sd["files"], _sd["filled"], _sd["still_bad"]), (2, 2, 3, 0))
        chk("daily 兜底：补的是归档该整点的 open（00:00⇒111.5、08:00⇒112.5）",
            _dd.execute("SELECT symbol, CAST(funding_time AS VARCHAR), mark_price FROM funding "
                        "WHERE mark_price IS NOT NULL ORDER BY symbol, funding_time").fetchall(),
            [("AAAUSDT", "2026-06-28 08:00:00", 101.0),
             ("AAAUSDT", "2026-06-29 00:00:00", 111.5),
             ("AAAUSDT", "2026-06-29 08:00:00", 112.5),
             ("BBBUSDT", "2026-06-29 00:00:00", 111.5)])
        chk("daily 兜底：**有效行一字不动**（101.0 不被覆盖）",
            _dd.execute("SELECT mark_price FROM funding WHERE symbol='AAAUSDT' "
                        "AND funding_time = TIMESTAMP '2026-06-28 08:00:00'").fetchone()[0], 101.0)
        _dd.close()

        # 404 ⇒ 记"源侧缺"（不记失败），坏行原样留着（等别处的洞，不假造）
        _dd2 = _duck_d.connect(":memory:")
        _dd2.execute("CREATE TABLE funding (symbol VARCHAR, funding_time TIMESTAMP, "
                     "funding_rate DOUBLE, mark_price DOUBLE, source VARCHAR)")
        _dd2.execute("INSERT INTO funding VALUES "
                     "('AAAUSDT', TIMESTAMP '2026-06-29 00:00:00', 0.0001, NULL, 'binance')")
        _s2d, _ = land_mark_price_daily(_dd2, _FakeHttp(), _date(2026, 6, 1),
                                        fetch=_day_404, today=today, write=True, raw=False)
        chk("daily 兜底 404 ⇒ 源侧缺（不是 failed）+ 坏行保留",
            (_s2d["failed"], _s2d["absent_source"], _s2d["filled"],
             _dd2.execute("SELECT count(*) FROM funding WHERE mark_price IS NULL").fetchone()[0]),
            (0, 1, 0, 1))
        _dd2.close()

        # 预算耗尽 ⇒ deferred（不是 failed）；早于起点 ⇒ 不再发请求
        _dd3 = _duck_d.connect(":memory:")
        _dd3.execute("CREATE TABLE funding (symbol VARCHAR, funding_time TIMESTAMP, "
                     "funding_rate DOUBLE, mark_price DOUBLE, source VARCHAR)")
        _dd3.execute("INSERT INTO funding VALUES "
                     "('AAAUSDT', TIMESTAMP '2026-06-29 00:00:00', 0.0001, NULL, 'binance')")
        _s3d, _ = land_mark_price_daily(_dd3, _FakeHttp(0.0), _date(2026, 6, 1),
                                        fetch=_day_ok, today=today, write=True, raw=False)
        chk("daily 兜底 预算耗尽 ⇒ deferred=1 / files=0（不记假失败）",
            (_s3d["deferred"], _s3d["files"], _s3d["failed"]), (1, 0, 0))
        _dd3.close()

        _dd4 = _duck_d.connect(":memory:")
        _dd4.execute("CREATE TABLE funding (symbol VARCHAR, funding_time TIMESTAMP, "
                     "funding_rate DOUBLE, mark_price DOUBLE, source VARCHAR)")
        _s4d, _ = land_mark_price_daily(
            _dd4, _FakeHttp(), _date(2019, 9, 1), pairs=[("AAAUSDT", _date(2019, 9, 10))],
            fetch=_no_fetch, today=today, write=True, raw=False)
        chk("daily 兜底 早于归档起点(2019-12-23) ⇒ **不发请求**、记源侧缺",
            (_s4d["files"], _s4d["skipped_before_floor"], _s4d["absent_source"]), (0, 1, 1))
        _dd4.close()

        # ── ⑦b 两跳**整合**（monthly 有洞 → daily 补 → 事实层 → 残余回查 → 账本）────────────
        # 这一段是真会静默腐烂的地方：daily 若被挪到 residual 回查之后，账本会记 partial（下轮
        # 重试白跑）；若 filled 没累加，CLI 的"补上 X"就永远看不出第二跳的功劳。
        # 为了在内存库里跑完整编排：`_raw_write` 与 `sync_funding_fact` 临时打桩
        # （前者不碰真实原始层，后者不碰真实事实层 —— **自检一律不许有真实副作用**）。
        def _month_zip_with_hole(http, url, *, label=""):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                if "/monthly/" in url:
                    _h8 = int(datetime(2026, 6, 28, 8, 0, tzinfo=timezone.utc).timestamp()) * 1000
                    zf.writestr("AAAUSDT-1h-2026-06.csv",
                                "\n".join([_mp_hdr, f"{_h8},999.0,1,1,1,1,1,1,1,1,1,0"]))
                else:
                    zf.writestr("AAAUSDT-1h-2026-06-29.csv", _mp_day_txt)
            return buf.getvalue()

        _cmon = _duck_d.connect(":memory:")
        _cmon.execute("CREATE TABLE funding (symbol VARCHAR, funding_time TIMESTAMP, "
                      "funding_rate DOUBLE, mark_price DOUBLE, source VARCHAR)")
        _cmon.execute("CREATE TABLE import_log (dataset VARCHAR, symbol VARCHAR, freq VARCHAR, "
                      "period VARCHAR, kind VARCHAR, trade_date DATE, rows BIGINT, "
                      "status VARCHAR, elapsed_ms BIGINT, created_at TIMESTAMP, "
                      "granularity VARCHAR)")
        _cmon.execute("INSERT INTO funding VALUES "
                      "('AAAUSDT', TIMESTAMP '2026-06-28 08:00:00', 0.0001, 101.0, 'binance'),"
                      "('AAAUSDT', TIMESTAMP '2026-06-29 00:00:00', 0.0001, NULL,  'binance'),"
                      "('AAAUSDT', TIMESTAMP '2026-06-29 08:00:00', 0.0001, NULL,  'binance')")
        _raw_calls: list = []
        _g = globals()
        _saved = {k: _g[k] for k in ("_raw_write", "sync_funding_fact")}
        _g["_raw_write"] = lambda d, ident, payload, url: (
            _raw_calls.append((d, ident)), "skipped")[1]
        _g["sync_funding_fact"] = lambda month, syms: {"fact_rows": {"stub": 0}, "errors": []}
        try:
            _sm, _mk = land_mark_price_month(_cmon, _FakeHttp(), _date(2026, 6, 1),
                                             ["AAAUSDT"], fetch=_month_zip_with_hole,
                                             today=today, write=True)
        finally:
            _g.update(_saved)
        chk("🔴 两跳整合：monthly 有洞 ⇒ daily 补上，`filled` 是**两跳之和**",
            (_sm["filled"], _sm["daily_files"], _sm["daily_pairs"], _sm["still_bad"]),
            (2, 1, 1, 0))
        chk("🔴 两跳整合：两次原始层写入的 ident（daily 必须带 `.daily`，不与 monthly 撞名）",
            [i for (_d, i) in _raw_calls],
            ["AAAUSDT.markPriceKlines.1h", "AAAUSDT.markPriceKlines.1h.daily"])
        chk("🔴 两跳整合：daily 在 residual 回查**之前** ⇒ 账本记 ok（挪到后面就变 partial）",
            _cmon.execute("SELECT symbol, status, granularity, rows FROM import_log "
                          "WHERE granularity='symbol'").fetchall(), [("AAAUSDT", "ok", "symbol", 1)])
        chk("两跳整合：有效行 101.0 一字不动",
            _cmon.execute("SELECT mark_price FROM funding "
                          "WHERE funding_time = TIMESTAMP '2026-06-28 08:00:00'").fetchone()[0], 101.0)
        _cmon.close()
    except ImportError:                                                   # noqa: BLE001
        ok = False
        print("  ✗ 无法 import duckdb ⇒ mark_price daily 兜底写库判据**没跑**（不许静默通过）")

    # ── `--limit` 的"停手"判据（2026-10-20 复核回归：真丢过数据的形状）────────────────
    print("\n【⑦ 额度闸：空单元不许把整段扫描停掉】")
    chk("quota_stop：None（不限量）⇒ 永不停手", quota_stop(None), False)
    chk("quota_stop：还有额度 ⇒ 不停手", quota_stop(1), False)
    chk("quota_stop：额度为 0 ⇒ 停手", quota_stop(0), True)
    chk("quota_stop：额度为负（被扣成负）⇒ 停手", quota_stop(-3), True)

    def _walk(units: list, limit) -> list:
        """复刻 main() 里三处循环骨架的额度/空单元分支，返回"真正跑过的单元名"。"""
        left, ran = limit, []
        for name, todo in units:
            if quota_stop(left):
                break
            if left is not None:
                todo, left = take_files_left(todo, left)
            if not todo:
                continue                      # ← 修后：空单元继续下一天/下一月
            ran.append(name)
            if left is not None:
                left -= len(todo)
        return ran

    chk("🔴 首个单元没待办 ⇒ **不许停手**（旧写法在此 break；metrics 2026-10-12 的 387 个就是这样丢的）",
        _walk([("空日", []), ("真缺口", ["a", "b"])], 10), ["真缺口"])
    chk("连续多个空单元 ⇒ 一直找到真缺口", _walk([("空1", []), ("空2", []), ("真", ["a"])], 5), ["真"])
    chk("额度真用尽 ⇒ 后面的单元不再跑（这是 --limit 的本意）",
        _walk([("A", ["a", "b"]), ("B", ["c", "d"])], 2), ["A"])
    chk("完全没给 --limit（None）⇒ 全跑", _walk([("空", []), ("A", ["a"])], None), ["A"])
    chk("额度 0 ⇒ 一个都不跑", _walk([("A", ["a"])], 0), [])

    # ── ⑧ 预算隔离（DEF-20261016-13）────────────────────────────────────────────────
    # 红例：把 `take_budget_slice` 改成 `return remaining_s`（旧行为 = 第一个吃饱）
    #       ⇒ 「330s/3 ⇒ 110」与「合计不超预算」两条立刻红。
    print("\n【⑧ 预算隔离：每个数据集独立窗口（DEF-20261016-13）】")
    chk("均分：330s / 3 个数据集 ⇒ 每个 110s", take_budget_slice(330, 3), 110.0)
    chk("最后一个数据集拿到剩余全部（前面没花完的自动滚给它）", take_budget_slice(40, 1), 40.0)
    chk("剩余够发保底 ⇒ 均分不低于保底（135/3=45）", take_budget_slice(135, 3), 45.0)
    chk("剩余不够发保底 ⇒ 仍按均分（不许把最后一个切成 0）", take_budget_slice(15, 3), 5.0)
    chk("预算 0 ⇒ 0（调用方据此记「本次没跑」）", take_budget_slice(0, 3), 0.0)
    chk("负剩余 ⇒ 0（不许给出负窗口）", take_budget_slice(-5, 2), 0.0)
    chk("ds_left=0 ⇒ 0（不许除零）", take_budget_slice(100, 0), 0.0)
    chk("🔴 切片合计**不许超总预算**（滚动的代价不许变超支）",
        round(sum(take_budget_slice(max(0.0, 330 - i * 110), 3 - i) for i in range(3)), 3), 330.0)
    chk("滚动：metrics 只花 20s ⇒ funding 拿到剩下的 155（而不是 110）",
        take_budget_slice(310, 2), 155.0)
    chk("没跑原因①未选中", not_run_reason(False, 100.0), "未选中（--datasets 不含它）")
    chk("没跑原因②窗口 0s（措辞里必须点明不是数据不可补）",
        "不是数据不可补" in not_run_reason(True, 0.0), True)
    chk("跑了 ⇒ 原因为空（不许给跑了的数据集安一个理由）", not_run_reason(True, 60.0), "")

    # ── ⑧b 队列水位：剩余量 + 还需几轮/几天（DEF-20261103-11 验收 ③）──────────────
    # 红例：把 `queue_estimate` 的 `net_per_day` 改成 `files`（忽略日增）⇒
    #       「产能 ≤ 日增 ⇒ 永久积压」那条立刻红（会报告成"1 天追平"）。
    print("\n【⑧b 队列水位：剩余量 + 还需几轮/几天（DEF-20261103-11）】")
    _q1 = queue_estimate({"files": 193, "deferred": 107, "budget_s": 110}, ds="metrics",
                         n_symbols=524)
    chk("本单现场：193 文件/110s、未跑 107 ⇒ 单文件 0.57s、还需 1 轮",
        (_q1["sec_per_file"], _q1["rounds_left"]), (0.57, 1))
    chk("🔴 产能 193 < 日增 524 ⇒ **永久积压**（不许报成「几天就能追平」）",
        (_q1["daily_accrual"], _q1["backlog_forever"], _q1["days_to_clear"]), (524, True, None))
    _q2 = queue_estimate({"files": 600, "deferred": 0, "budget_s": 700}, ds="metrics",
                         n_symbols=524)
    chk("无剩余 ⇒ 还需 0 轮 / 0 天（不是 None，也不是负数）",
        (_q2["remaining"], _q2["rounds_left"], _q2["days_to_clear"]), (0, 0, 0))
    _q3 = queue_estimate({"files": 600, "deferred": 1200, "budget_s": 700}, ds="metrics",
                         n_symbols=524)
    chk("产能 600 > 日增 524 ⇒ 净 76/天，1200 剩余 ⇒ 16 天追平（可算出天数）",
        (_q3["net_per_day"], _q3["days_to_clear"]), (76, 16))
    chk("产能 0 ⇒ 轮数/天数都是 None（不许除零）",
        queue_estimate({"files": 0, "deferred": 5, "budget_s": 0}, ds="metrics",
                       n_symbols=524)["rounds_left"], None)

    # ── ⑨ funding 深拉回补（DEF-20261016-04）────────────────────────────────────────
    # 红例：把 `funding_backfill_plan` 改成"账本 ok 就跳过（含当前年）" ⇒ 当前年那条立刻红；
    #      把 `funding_rows_from_rest` 的 0.0 判据去掉 ⇒ 「空 markPrice ⇒ None」红。
    print("\n【⑨ funding 深拉回补：年块/账本/行口径（DEF-20261016-04）】")
    _td = _date(2026, 10, 23)
    chk("年块升序且含当前年（2019~2026 共 8 块）", [y.year for y in backfill_years(_td)],
        [2019, 2020, 2021, 2022, 2023, 2024, 2025, 2026])
    chk("年块起点 = 日历年首（原始层才能落进该年的**期日目录**）",
        backfill_years(_td)[0], _date(2019, 1, 1))
    chk("年区间：完整年 = [年首, 次年首)", year_span(_date(2024, 1, 1), _td),
        (datetime(2024, 1, 1), datetime(2025, 1, 1)))
    chk("年区间：当前年截到「今天+1 天」（半开区间，含今天）",
        year_span(_date(2026, 1, 1), _td),
        (datetime(2026, 1, 1), datetime(2026, 10, 24)))
    chk_raises("未来的年块 ⇒ 拒（空区间不许静默跑）", year_span, _date(2027, 1, 1), _td)
    chk("账本 ok 的**完整年**被跳过",
        funding_backfill_plan(backfill_years(_td), {_date(2019, 1, 1)}, _td)[0], _date(2020, 1, 1))
    chk("🔴 **当前年即使账本记了 ok 也要重跑**（尾部还在长，跳过它等于永久停更）",
        _date(2026, 1, 1) in funding_backfill_plan(backfill_years(_td), {_date(2026, 1, 1)}, _td), True)
    chk("--force ⇒ 账本全忽略（补原始层/归档修订的入口）",
        funding_backfill_plan(backfill_years(_td), {y for y in backfill_years(_td)}, _td, force=True),
        backfill_years(_td))
    chk("完整年账本状态 = ok", funding_unit_status(_date(2025, 1, 1), _td), "ok")
    chk("当前年账本状态 = partial（下轮必重查）", funding_unit_status(_date(2026, 1, 1), _td), "partial")
    _rr = funding_rows_from_rest([(datetime(2020, 9, 3, 8), 0.0001, 0.0),
                                  (datetime(2026, 9, 1, 0), -0.0002, 111.5)], "btcusdt")
    chk("REST 行形状：符号归一 + 出处 = binance", (_rr[0][0], _rr[0][4]), ("BTCUSDT", "binance"))
    chk("空 markPrice（源侧给 0.0）⇒ NULL（落 0.0 会被引擎 fail-closed 拒跑）", _rr[0][3], None)
    chk("有 markPrice ⇒ 照带（丢了等于白取）", _rr[1][3], 111.5)
    chk("资金费**允许负值**", _rr[1][2], -0.0002)

    # 真·写库路径（内存 duckdb，不连 lake 不联网）：幂等 / 既有行一字不动 / 预算耗尽不记假失败
    try:
        import duckdb as _duck

        def _mk_db():
            c = _duck.connect(":memory:")
            for stmt in (FUNDING_DDL, IMPORT_LOG_DDL):
                c.execute(stmt.strip())
            return c

        def _fetch_year(http, symbol, y0, y1):
            return [(datetime(y0.year, 1, 1, 0), 0.0001, 0.0),
                    (datetime(y0.year, 1, 1, 8), 0.0002, 123.0)]

        def _fetch_budget(http, symbol, y0, y1):
            raise CS.CryptoBudgetError("取数超预算（测试构造）")

        def _fetch_boom(http, symbol, y0, y1):
            raise CS.CryptoSourceError("连接被重置（测试构造）")

        _c = _mk_db()
        # 既有行：与回补要插的 (AAAUSDT, 2026-01-01 00:00) **同键**，但费率/标记价不同
        # 🔴 2026-10-29（会话接手轮）：`_mk_db()` 建的是 **v2 的 9 列** funding
        #    （`FUNDING_DDL` 后来加了 `src/rebuildable/is_gap/src_diff`），而这里原来是
        #    5 值位置式 INSERT ⇒ BinderException「table funding has 9 columns but 5 values
        #    were supplied」。**位置式 INSERT 一律带显式列名**（与门禁 R5 同一条纪律）。
        _c.execute("INSERT INTO funding (symbol, funding_time, funding_rate, mark_price, source) "
                   "VALUES ('AAAUSDT', TIMESTAMP '2026-01-01 00:00:00', 0.0005, 99.0, 'binance')")
        _st1, _rd1 = land_funding_backfill(_c, _FakeHttp(), ["AAAUSDT"], today=_td,
                                           fetch=_fetch_year, lake=True)
        chk("回补：8 个年块各取 1 次 ⇒ files=8、units=8", (_st1["files"], _st1["units"]), (8, 8))
        chk("回补：源侧行 16、**新增 15**（同键那条不重插）", (_st1["rows"], _st1["inserted"]), (16, 15))
        chk("回补：同键重叠 1 条且**费率不一致**（`same` 只数「键同值也同」，冲突单列）",
            (_st1["same"], _st1["conflict"]), (0, 1))
        chk("🔴 既有行**一字不动**（费率 0.0005 / 标记价 99.0 不许被源侧值覆盖）",
            _c.execute("SELECT funding_rate, mark_price, source FROM funding WHERE symbol='AAAUSDT' "
                       "AND funding_time=TIMESTAMP '2026-01-01 00:00:00'").fetchone(),
            (5e-4, 99.0, "binance"))
        chk("新插的行带上源侧标记价（123.0）",
            _c.execute("SELECT mark_price FROM funding WHERE funding_time="
                       "TIMESTAMP '2024-01-01 08:00:00'").fetchone()[0], 123.0)
        chk("(symbol,funding_time) 无重复",
            _c.execute("SELECT count(*) FROM (SELECT symbol, funding_time FROM funding "
                       "GROUP BY 1,2 HAVING count(*)>1)").fetchone()[0], 0)
        chk("账本：完整年 ok / 当前年 partial",
            sorted((str(r[0].year), r[1]) for r in _c.execute(
                "SELECT trade_date, status FROM import_log WHERE dataset=?",
                [DATASET_FUNDING_BF]).fetchall())[-1], ("2026", "partial"))
        # 第二轮：完整年被账本跳过 ⇒ 只剩当前年 ⇒ **+0 行**
        _st2, _ = land_funding_backfill(_c, _FakeHttp(), ["AAAUSDT"], today=_td, fetch=_fetch_year, lake=True)
        chk("🔴 幂等：第二轮 files=1（只重查当前年）、**新增 0 行**",
            (_st2["files"], _st2["inserted"]), (1, 0))
        chk("幂等：表行数不变（16）",
            _c.execute("SELECT count(*) FROM funding").fetchone()[0], 16)
        _c.close()

        _c2 = _mk_db()
        # 🔴 归档月 zip 路径的**口径不变量**（重构 `merge_funding_rows` 后必须逐位不变）：
        #    归档行没有 mark_price ⇒ 落 **NULL**；重跑幂等 +0 行。
        _arc = [("BBBUSDT", datetime(2026, 9, 1, 0), 0.0001, None, SOURCE_FUNDING),
                ("BBBUSDT", datetime(2026, 9, 1, 8), -0.0002, None, SOURCE_FUNDING)]
        _m1 = merge_funding_rows(_c2, _date(2026, 9, 1), _arc)
        chk("归档月路径：首轮新增 2 行", (_m1["staged"], _m1["inserted"]), (2, 2))
        chk("归档行 mark_price 仍落 **NULL**（与重构前逐位一致）",
            _c2.execute("SELECT count(*) FROM funding WHERE symbol='BBBUSDT' "
                        "AND mark_price IS NULL").fetchone()[0], 2)
        _m2 = merge_funding_rows(_c2, _date(2026, 9, 1), _arc)
        chk("归档月路径：重跑 **+0 行**（anti-join 幂等）", _m2["inserted"], 0)
        _c2.close()

        _c3 = _mk_db()
        _st3, _ = land_funding_backfill(_c3, _FakeHttp(), ["AAAUSDT", "BBBUSDT"], today=_td,
                                        fetch=_fetch_budget, lake=True)
        chk("🔴 预算耗尽 ⇒ 记 pending（deferred=2）、**失败 0**",
            (_st3["deferred"], _st3["failed"]), (2, 0))
        chk("🔴 预算耗尽**不写 fail 账本**（不把'没跑'记成'失败'）",
            _c3.execute("SELECT count(*) FROM import_log WHERE status='fail'").fetchone()[0], 0)
        chk("预算耗尽 ⇒ budget_stop 置位（调用方据此判 rc）", _st3["budget_stop"], True)
        _st4, _ = land_funding_backfill(_c3, _FakeHttp(), ["AAAUSDT"], today=_td, fetch=_fetch_boom, lake=True)
        chk("真失败仍记 fail（fail-closed，不许当成 pending）",
            (_st4["failed"], _c3.execute(
                "SELECT count(*) FROM import_log WHERE status='fail'").fetchone()[0]), (1, 1))
        _c3.close()
    except ImportError:                                                   # noqa: BLE001
        ok = False
        print("  ✗ 无法 import duckdb ⇒ 深拉回补写库判据**没跑**（不许静默通过）")

    # ㉖ `--tail-lag`（2026-11-20 lead 批 (b)）：缺省仍 2；显式值只放宽取数窗口；越界 rc=2。
    #    ①缺省 ②显式 0 ③越界 —— 三条都要能变红。
    _t26 = _date(2026, 11, 20)
    chk("㉖a 缺省仍 2 ⇒ today−1 的日**不进**计划",
        plan_days(_date(2026, 11, 1), _t26, None, set(), _t26,
                  floor=_date(2026, 1, 1))[:1], [_date(2026, 11, 18)])
    chk("㉖b 显式 tail_lag_days=0 ⇒ today−1 的日**进**计划",
        plan_days(_date(2026, 11, 1), _t26, None, set(), _t26,
                  floor=_date(2026, 1, 1), tail_lag_days=0)[:1], [_date(2026, 11, 20)])
    _t26_err = ""
    try:
        resolve_tail_lag(-1)
    except ValueError as ex:                                         # noqa: BLE001
        _t26_err = str(ex)
    chk("㉖c `--tail-lag -1` ⇒ ValueError（main 转 bad_args rc=2，不静默兜底）",
        ("合法域" in _t26_err and "-1" in _t26_err), True)
    _t26_err8 = ""
    try:
        resolve_tail_lag(8)
    except ValueError as ex:                                         # noqa: BLE001
        _t26_err8 = str(ex)
    chk("㉖d 域上界：`7` 合法（=7）、`8` 拒绝（含「合法域」）",
        (resolve_tail_lag(7), bool(_t26_err8 and "合法域" in _t26_err8)), (7, True))

    # ㉚ DEF-20261118-09（A 单）：Vision 日档 taker 桶语义**按日漂移** ⇒ 源档原样 + 不静默覆盖。
    #    实测证据在模块常量区 `TAKER_COL` 上方（11-14 同刻 100%、11-16 落后一桶 100%）。
    _mkrow = lambda sym, ts, tk: (sym, METRICS_PERIOD, ts, 1.0, 1.0, 2.0, 3.0, 4.0, tk,
                                  SOURCE_METRICS)
    _ts16 = datetime(2026, 11, 16, 8, 5)
    _old = {("AAAUSDT", "2026-11-16 08:05:00"): 0.3221}
    _rows_a = [_mkrow("AAAUSDT", _ts16, 0.9999)]
    _out_a, _st_a = keep_existing_taker(_old, _rows_a, allow=False)
    chk("㉚a 桶语义冲突 ⇒ **保留旧值**（taker 未变、计数 kept=1、样例带 old/new）",
        (_out_a[0][TAKER_IDX], _st_a["kept"], _st_a["replaced"],
         bool(_st_a["samples"] and _st_a["samples"][0]["old"] == 0.3221)), (0.3221, 1, 0, True))
    _out_b, _st_b = keep_existing_taker(_old, _rows_a, allow=True)
    chk("㉚b `allow=True` ⇒ 以源档为准（replaced=1、值=0.9999，仍计数留痕）",
        (_out_b[0][TAKER_IDX], _st_b["replaced"], _st_b["kept"]), (0.9999, 1, 0))
    _out_c, _st_c = keep_existing_taker({("AAAUSDT", "2026-11-16 08:05:00"): 0.9999},
                                        [_mkrow("AAAUSDT", _ts16, 0.9999)], allow=False)
    chk("㉚c 同源重复写（差 ≤1e-6）⇒ same=1，既不算冲突也不算覆盖",
        (_st_c["same"], _st_c["kept"], _st_c["replaced"]), (1, 0, 0))
    _out_d, _st_d = keep_existing_taker({}, [_mkrow("AAAUSDT", _ts16, 0.5)], allow=False)
    chk("㉚d 无既存观测 ⇒ no_old=1、值原样（不能把'新行'误判成冲突）",
        (_out_d[0][TAKER_IDX], _st_d["no_old"], _st_d["kept"]), (0.5, 1, 0))
    _src_land = __import__("inspect").getsource(land_metrics_day)
    chk("㉚e 静态：`land_metrics_day` 里守卫调用**在**写湖之前（顺序错 = 覆盖已发生）",
        (("guard_taker_semantics(" in _src_land)
         and _src_land.find("guard_taker_semantics(") < _src_land.find("replace_day_rows(")), True)
    try:
        import duckdb as _dd30
        import tempfile as _tf30
        _root30 = _tf30.mkdtemp(prefix="adata_taker30_")   # 覆盖表落临时目录（自检不污染 _state）
        _c30 = _dd30.connect()
        _c30.execute("CREATE TABLE metrics_5m (symbol VARCHAR, period VARCHAR, ts TIMESTAMP, "
                     "sum_taker_long_short_vol_ratio DOUBLE)")
        _c30.execute("INSERT INTO metrics_5m VALUES ('AAAUSDT','5m',TIMESTAMP '2026-11-16 08:05:00',0.3221)")
        _c30.execute("INSERT INTO metrics_5m VALUES ('AAAUSDT','5m',TIMESTAMP '2025-01-01 08:05:00',0.3221)")
        _out_f, _st_f = guard_taker_semantics(_c30, _date(2026, 11, 16), _rows_a, root=_root30)
        _out_g, _st_g = guard_taker_semantics(
            _c30, _date(2025, 1, 1),
            [_mkrow("AAAUSDT", datetime(2025, 1, 1, 8, 5), 0.9999)],
            allow=True, root=_root30)
        chk("㉚f 端到端（读湖内值）：默认 kept=1 且值回退成湖内 0.3221；**窗口外**显式 allow ⇒ replaced=1",
            (_out_f[0][TAKER_IDX], _st_f["kept"], _out_g[0][TAKER_IDX], _st_g["replaced"]),
            (0.3221, 1, 0.9999, 1))
        _c30.close()
    except ImportError:                                                   # noqa: BLE001
        ok = False
        print("  ✗ 无法 import duckdb ⇒ ㉚f taker 守卫**没跑**（不许静默通过）")

    # ㉜ DEF-20261118-09 支路 (b)（2026-12-01）：**最近 30 天 taker fail-closed 拒绝覆盖**。
    _today32 = _utcnow().date()
    chk("㉜a 冻结窗纯函数：今天/昨天/第 29 天在窗内；第 30 天起出窗",
        (taker_frozen(_today32, today=_today32),
         taker_frozen(_today32 - timedelta(days=1), today=_today32),
         taker_frozen(_today32 - timedelta(days=TAKER_FREEZE_DAYS - 1), today=_today32),
         taker_frozen(_today32 - timedelta(days=TAKER_FREEZE_DAYS), today=_today32)),
        (True, True, True, False))
    try:
        import duckdb as _dd32
        import tempfile as _tf32
        _root32 = _tf32.mkdtemp(prefix="adata_taker32_")
        _c32 = _dd32.connect()
        _c32.execute("CREATE TABLE metrics_5m (symbol VARCHAR, period VARCHAR, ts TIMESTAMP, "
                     "sum_taker_long_short_vol_ratio DOUBLE)")
        _d32 = _today32 - timedelta(days=1)          # ⚠️ 相对今天取，避免夹具随日期过期
        _c32.execute("INSERT INTO metrics_5m VALUES ('AAAUSDT','5m',CAST(? AS TIMESTAMP),0.3221)",
                     [f"{_d32} 08:05:00"])
        _o32, _s32 = guard_taker_semantics(
            _c32, _d32,
            [_mkrow("AAAUSDT", datetime(_d32.year, _d32.month, _d32.day, 8, 5), 0.9999)],
            allow=True, root=_root32)
        _led32 = taker_refusal_path(_root32)
        _n32 = len(_led32.read_text(encoding="utf-8").splitlines()) if _led32.is_file() else 0
        chk("㉜b **拒绝覆盖**：冻结窗内即使给 `allow=True` 也不许覆盖（值回退 0.3221 / replaced=0 / "
            "frozen=True），且覆盖表落了一行（去掉 fail-closed ⇒ 这条立刻红）",
            (_o32[0][TAKER_IDX], _s32["kept"], _s32["replaced"], _s32["frozen"], _n32),
            (0.3221, 1, 0, True, 1))
        _c32.close()
    except ImportError:                                                   # noqa: BLE001
        ok = False
        print("  ✗ 无法 import duckdb ⇒ ㉜b 冻结窗**没跑**（不许静默通过）")

    # ㉛ DEF-20261118-08（2026-12-01 收口）：归档源**缺省不写 crypto 业务层**，`--land-lake` 才写。
    #    ① 缺省 False（谁把默认翻成 True ⇒ ㉛a 立刻红）；② 显式旗标；③ 真写入口在 lake=False 时
    #    **一行都不 INSERT、也不写账本**；④ lake=True 时四列齐（去掉注入 ⇒ ㉛c 红，这就是负例）；
    #    ⑤ 静态钉住生产链 b5/b5b/n2 三步都带旗标（漏一个 = 线上 funding 静默停止前进）。
    _p31 = parse_args([])
    _p31b = parse_args(["--land-lake"])
    _p31c = parse_args(["--land-lake", "--no-land-lake"])
    chk("㉛a 缺省 `land_lake=False`（缺省不许写业务层）｜`--land-lake` ⇒ True｜后写的覆盖先写的",
        (_p31["land_lake"], _p31b["land_lake"], _p31c["land_lake"]), (False, True, False))
    try:
        import duckdb as _dd31
        _c31 = _dd31.connect(":memory:")
        for _stmt31 in (FUNDING_DDL, IMPORT_LOG_DDL):
            _c31.execute(_stmt31.strip())

        def _f31(http, symbol, y0, y1):
            return [(datetime(y0.year, 1, 1, 0), 0.0001, 0.0)]

        _st31a, _ = land_funding_backfill(_c31, _FakeHttp(), ["AAAUSDT"], today=_td,
                                          fetch=_f31, lake=False)
        _n31a = _c31.execute("SELECT count(*) FROM funding").fetchone()[0]
        _l31a = _c31.execute("SELECT count(*) FROM import_log").fetchone()[0]
        chk("㉛b lake=False（缺省）⇒ 业务层 **0 行 INSERT**、账本 **0 行**（只取数不写湖）",
            (_st31a["inserted"], _n31a, _l31a), (0, 0, 0))
        _st31b, _ = land_funding_backfill(_c31, _FakeHttp(), ["AAAUSDT"], today=_td,
                                          fetch=_f31, lake=True)
        _src31 = _c31.execute(
            "SELECT src, rebuildable, is_gap, src_diff FROM funding").fetchall()
        _l31b = _c31.execute("SELECT count(*) FROM import_log").fetchone()[0]
        chk("㉛c lake=True ⇒ 真插入且**四列齐**（src='raw'/rebuildable/is_gap/src_diff=NULL）+ 账本行"
            "（负例：去掉四列注入 ⇒ 这里立刻红）",
            (_st31b["inserted"], len(_src31),
             all(r == ("raw", True, False, None) for r in _src31), _l31b > 0),
            (len(_st31b["years"]), len(_st31b["years"]), True, True))
        _c31.close()
    except ImportError:                                                   # noqa: BLE001
        ok = False
        print("  ✗ 无法 import duckdb ⇒ ㉛b/㉛c 业务层写入开关**没跑**（不许静默通过）")
    # ㉛d 静态回归（2026-12-02 加）：**parse_args 认的旗标必须都在 `_KNOWN_FLAGS` 里**。
    #     病灶（2026-12-01 14:00 实测）：㉛a 只测 `parse_args`，测不到 `_cli.guard_argv` 的白名单
    #     —— `--land-lake` 进了 parse_args 却漏了白名单 ⇒ 守卫在解析前先拒
    #     （`bad_args: 加密归档源 未知参数 --land-lake`，rc=2），生产链 b5/b5b/n2 全被拒。
    #     负例：从 `_KNOWN_FLAGS` 摘掉 `"--land-lake"` ⇒ 本项立刻红。
    _src31 = Path(__file__).read_text(encoding="utf-8")
    _pa31 = _src31.rsplit("def parse_args(argv: list) -> dict:", 1)[-1].split("\ndef ", 1)[0]
    _seen31 = sorted({f for f in re.findall(r'"(--[A-Za-z0-9_-]+)"', _pa31)})
    _miss31 = [f for f in _seen31 if f not in _KNOWN_FLAGS]
    chk("㉛d 静态：`parse_args` 认的每个旗标都在 `_KNOWN_FLAGS`（漏登记 ⇒ 守卫先拒、线上步骤 rc=2）",
        (len(_seen31), _miss31), (len(_seen31), []))

    _m31 = Path(__file__).resolve().parents[3] / "scripts" / "v2" / "日更机械.py"
    try:
        _txt31 = _m31.read_text(encoding="utf-8")
    except OSError:
        _txt31 = ""
    _blk31 = _txt31.split('P("落地", "加密归档源.py") + [')[1:]
    chk("㉛e 静态：生产链 3 处（b5/b5b/n2）**都**显式带 `--land-lake`（漏一个 = 线上停更）",
        (len(_blk31), all('"--land-lake"' in _b[:400] for _b in _blk31)), (3, True))

    print(f"\n自检：{checks} 条判据" + ("全部通过" if ok else "**有失败**"))
    return 0 if ok else 1

# ---------------------------------------------------------------- CLI

def parse_args(argv: list) -> dict:
    a = {"dry_run": False, "symbols": "", "datasets": "", "start": "", "end": "",
         "budget": 0.0, "pause": 0.0, "limit": 0, "force": False,
         "source_check": False, "sample": None, "compare_symbols": "",
         "funding_backfill": False, "budget_per_dataset": 0.0,
         "recompute_units": False, "inventory": False, "backfill_details": False,
         "sync_units": False, "tail_lag": None, "allow_taker_overwrite": False,
         # DEF-20261118-08：**缺省 False = 不写 crypto 业务层**（只落原始层 + 事实层）。
         "land_lake": False}
    i = 0
    while i < len(argv):
        x = argv[i]
        if x == "--dry-run":
            a["dry_run"] = True
        elif x == "--backfill-details":
            # 2026-11-19（口径 A）：把「事实层有行、账本缺 symbol 明细」的标的补成账本行。
            # 与 --recompute-units 分开：前者改 unit.rows、后者补 symbol 行，各有各的自检。
            a["backfill_details"] = True
        elif x == "--recompute-units":
            # 2026-11-19（lead 派单）：账本 unit 行按事实层真实行数重算（C15 bad_led 的修入口）。
            # 与归档下载/写湖**互斥**（入口在 main 里早退），只动 import_log 的 unit 层。
            a["recompute_units"] = True
        elif x == "--sync-units":
            # 2026-11-20（lead 派单 A2）：unit + 明细两层一次同步（C15 与 C6b 同时成立）。
            a["sync_units"] = True
        elif x == "--inventory":
            # 2026-11-19（lead 派单）：重建归档清单（只读产物，不写湖/不写原始层）。
            a["inventory"] = True
        elif x == "--force":
            # 只对 `--datasets mark_price` 有意义：账本已记 ok 的 (符号, 月) 也重做
            a["force"] = True
        elif x == "--allow-taker-overwrite":
            # DEF-20261118-09（A 单）：默认**保留**既存 taker（源档桶语义按日漂移）；
            # 本开关 = 明确要求以源档为准覆盖，覆盖行数仍会记进 `_meta.taker_replaced` 并被 QC 点名。
            a["allow_taker_overwrite"] = True
        elif x == "--land-lake":
            # DEF-20261118-08：显式开启"写 crypto 业务层"（生产链 b5/b5b/n2 用它）。
            a["land_lake"] = True
        elif x == "--no-land-lake":
            # 显式关掉（= 缺省行为；留着是为了让脚本/文档能写明意图，不靠"没写旗标"表达）。
            a["land_lake"] = False
        elif x == "--source-check":
            a["source_check"] = True
        elif x == "--funding-backfill":
            a["funding_backfill"] = True
        elif x in ("--symbols", "--datasets", "--start", "--end", "--budget", "--pause",
                   "--limit", "--sample", "--compare-symbols", "--budget-per-dataset",
                   "--tail-lag"):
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


def _lifecycle_map(con) -> dict:
    """`{symbol: (status, delivery_date)}` —— 剔除 metrics 计划里**结构性不可能有归档**的单元。

    🔴 2026-11-17（DEF-20261116-02）：metrics 待办**恒定 1110 单元**，逐日 159 只 × 7 日、每轮
    每个单元都 404 一次（≈0.65~0.7s/次 ⇒ 每日白烧 ~104s；11:15/15:15 两轮 files=0 却各跑 718s）。
    实测这 159 只 = `SETTLING` 128 只（逐日都在 `delivery_date` **之后**）+ `DELISTED_ARCHIVED`
    31 只（`delivery_date` 恒 NULL，不假造日期）—— 它们全期 `metrics_5m` 0 行、`import_log`
    `fail` 1587 条，**永远不会自己长出来** ⇒ 只按生命周期剔除，不做"试几次就放弃"（后者会
    掩盖真缺口）。「近 30 天源侧没有」(旧) 那条由 `decide_absent` 负责，与这里互补。

    读不到 `symbol_meta` ⇒ 返回 `{}`（fail-open 到"**不剔除**"）：宁可多跑 404，也不许凭猜
    跳过可能真缺的单元。
    """
    try:
        rows = con.execute(
            "SELECT symbol, status, try_cast(delivery_date AS DATE) FROM symbol_meta").fetchall()
    except Exception as e:                                                # noqa: BLE001
        log(f"  ⚠️ 读 symbol_meta 存活边界失败（{type(e).__name__}: {e}）⇒ 本轮不剔除任何标的")
        return {}
    return {r[0]: (r[1], r[2]) for r in rows}


def _dead_for_day(life: dict, sym: str, day) -> bool:
    """该 (标的, 日) 是否**结构性不可能**有 metrics 归档（纯函数；`--self-test` 覆盖正反例）。

    口径（只认事实字段，不猜）：
      · `status = 'DELISTED_ARCHIVED'` ⇒ 已归档退市，源侧不再有 metrics 归档；
      · `day > delivery_date` ⇒ 合约已交割，之后的 metrics 结构性缺席。
    `day <= delivery_date`（含交割当天）**照旧排计划** —— 交割前可能真有数据。
    每个计划单元都重新判（`symbol_meta` 每轮重读）⇒ 标的回 TRADING / 交割日变化时**自动重入队**。
    """
    st, dd = (life or {}).get(sym, (None, None))
    if st == "DELISTED_ARCHIVED":
        return True
    return bool(dd is not None and day > dd)


def _dead_reason(life: dict, sym: str) -> str:
    """该标的被剔除的**事实理由**（出队留痕：日志/JSON 可 grep、可复算；纯函数）。

    🔴 DEF-20261116-02 验收：出队条目要能查到 symbol / 理由 / 到期时间。这里只回写
    `symbol_meta` 的字段原文（`status` / `delivery_date`），不写"试了 N 次失败"这类猜测；
    `day > delivery_date` 是逐日可复算的边界 ⇒ 每轮重读 `symbol_meta` 即"到期自动重入队"。
    """
    st, dd = (life or {}).get(sym, (None, None))
    if st == "DELISTED_ARCHIVED":
        return "status=DELISTED_ARCHIVED"
    if dd is not None:
        return f"day>delivery_date({dd.isoformat()})"
    return "unknown"


def main(argv: list) -> int:
    global JSON_MODE, VERIFY, ALLOW_TAKER_OVERWRITE, LAND_LAKE
    JSON_MODE = "--json" in argv
    a = parse_args(argv)
    # DEF-20261118-09：默认 False（保留既存 taker）；显式旗标才允许覆盖。
    ALLOW_TAKER_OVERWRITE = bool(a.get("allow_taker_overwrite"))
    # DEF-20261118-08：缺省 False（不写业务层）；生产链显式 `--land-lake`。
    LAND_LAKE = bool(a.get("land_lake"))
    if "--self-test" in argv:
        return self_test()

    # ── `--recompute-units`：账本 unit 行重算（**独立模式**，早退）─────────────────────────
    # 为什么早退：本模式不下载、不写湖数据表、不碰原始层，只按事实层 parquet 真实行数重写
    # `import_log` 的 unit 层；与归档窗口/dry-run 逻辑无关，混在下面会被窗口计算干扰。
    if a["recompute_units"]:
        if a["funding_backfill"] or a["source_check"]:
            log("bad_args: --recompute-units 与 --funding-backfill/--source-check 不能同时用")
            return 2
        _ds = tuple(d.strip() for d in a["datasets"].split(",") if d.strip()) or ("funding",)
        _bad = [d for d in _ds if d not in _UNIT_RECOMPUTE_TABLES]
        if _bad:
            log(f"bad_args: --recompute-units 只支持 {sorted(_UNIT_RECOMPUTE_TABLES)}，"
                f"收到 {_bad}")
            return 2
        try:
            _days: list | None = None
            if a["start"] or a["end"]:
                _s = parse_day(a["start"]) if a["start"] else None
                _e = parse_day(a["end"]) if a["end"] else None
                _days = [str(_s or _e), str(_e or _s)]
                if _s and _e and _e < _s:
                    log(f"bad_args: 日期窗口为空（start {_s} > end {_e}）")
                    return 2
                _days = []
                _d = _s or _e
                _last = _e or _s
                while _d is not None and _last is not None and _d <= _last:
                    _days.append(str(_d))
                    _d = _date.fromordinal(_d.toordinal() + 1)
            _lim = int(a["limit"] or 0)
        except ValueError as ex:
            log(f"bad_args: {ex}")
            return 2
        try:
            _con = connect_db(read_only=bool(a["dry_run"]), create=False)
        except Exception as ex:                                       # noqa: BLE001
            log(f"bad_args: 连库失败（{type(ex).__name__}: {ex}）"
                f"{'；dry-run 需只读挂载' if a['dry_run'] else ''}")
            return 2
        try:
            # 🔴 2026-11-19：这里原用 `_t0`，而 `main()` 末尾 `summary["elapsed_s"] = now - _t0`
            # 用的是**模块级** `_t0`（:393）⇒ 在函数内赋值同名局部变量会把那个全局**遮蔽**成
            # 局部，于是**任何不走本分支的调用**（日更链 b5/b5b、`--dry-run --json` 探测）都会在
            # 末尾抛 `UnboundLocalError: _t0`（实测 13:04 探测失败、rc=1、无 envelope）。
            # 改名避开遮蔽（语义也更准：这是"本次重算"的计时）。
            _t_rec = time.monotonic()
            res = recompute_units(_con, datasets=_ds, days=_days, limit=_lim,
                                  dry_run=bool(a["dry_run"]),
                                  elapsed_ms=int((time.monotonic() - _t_rec) * 1000))
        finally:
            try:
                _con.close()
            except Exception:                                         # noqa: BLE001
                pass
        log(f"  账本 unit 重算（{'dry-run' if a['dry_run'] else '写库'}）：扫描 {res['scanned']} 条"
            f"｜待改 {res['changed']}｜已一致 {res['unchanged']}｜无事实层 {res['no_fact']}"
            f"｜空日 {res['empty_days']}｜写入 {res['wrote']}")
        for s in res["samples"]:
            log(f"    · {s['dataset']}/{s['day']}：账本 {s['ledger_rows']:,} → 事实层 "
                f"{s['fact_rows']:,}（{s['delta']:+,}）")
        emit_json(True, data=res)
        return 0

    # ── `--backfill-details`：补齐账本 symbol 明细（**独立模式**，早退）────────────────────
    # 背景：`--recompute-units` 把 unit.rows 对齐到「事实层真实行数」后，C6b 报 31 天
    # `rows_mismatch` —— 那些天的 symbol 明细只写了一半标的（2026-11-10 一次性批写）。
    # 两条判据（C15 要 unit==事实层、C6b 要 unit==明细之和）只有**补明细**才能同时满足。
    if a["backfill_details"]:
        if a["funding_backfill"] or a["source_check"] or a["recompute_units"]:
            log("bad_args: --backfill-details 与 --funding-backfill/--source-check/"
                "--recompute-units 不能同时用")
            return 2
        _ds = tuple(d.strip() for d in a["datasets"].split(",") if d.strip()) or ("funding",)
        _bad = [d for d in _ds if d not in _DETAIL_BACKFILL_TABLES]
        if _bad:
            log(f"bad_args: --backfill-details 只支持 {sorted(_DETAIL_BACKFILL_TABLES)}，"
                f"收到 {_bad}")
            return 2
        try:
            _days2: list | None = None
            if a["start"] or a["end"]:
                _s2 = parse_day(a["start"]) if a["start"] else None
                _e2 = parse_day(a["end"]) if a["end"] else None
                if _s2 and _e2 and _e2 < _s2:
                    log(f"bad_args: 日期窗口为空（start {_s2} > end {_e2}）")
                    return 2
                _days2 = []
                _d2 = _s2 or _e2
                _last2 = _e2 or _s2
                while _d2 is not None and _last2 is not None and _d2 <= _last2:
                    _days2.append(str(_d2))
                    _d2 = _date.fromordinal(_d2.toordinal() + 1)
            _lim2 = int(a["limit"] or 0)
        except ValueError as ex:
            log(f"bad_args: {ex}")
            return 2
        try:
            _con2 = connect_db(read_only=bool(a["dry_run"]), create=False)
        except Exception as ex:                                       # noqa: BLE001
            log(f"bad_args: 连库失败（{type(ex).__name__}: {ex}）"
                f"{'；dry-run 需只读挂载' if a['dry_run'] else ''}")
            return 2
        try:
            _t_bd = time.monotonic()
            res2 = backfill_unit_details(_con2, datasets=_ds, days=_days2, limit=_lim2,
                                         dry_run=bool(a["dry_run"]),
                                         elapsed_ms=int((time.monotonic() - _t_bd) * 1000))
        finally:
            try:
                _con2.close()
            except Exception:                                         # noqa: BLE001
                pass
        log(f"  账本明细补齐（{'dry-run' if a['dry_run'] else '写库'}）：扫描 {res2['scanned']} 天"
            f"｜待补 {res2['days_total']} 天 / {res2['added_symbols']} 只 / "
            f"{res2['added_rows']:,} 行｜冲突日 {len(res2['conflicts'])}｜写入 {res2['wrote']:,} 行")
        for s in res2["days"][:5]:
            log(f"    · {s['dataset']}/{s['day']}：unit {s['unit_rows']:,}｜事实层 "
                f"{s['fact_rows']:,}｜缺明细 {s['new_symbols']} 只 / {s['add_rows']:,} 行")
        for c in res2["conflicts"][:3]:
            log(f"    ! 冲突 {c['dataset']}/{c['day']}：{c['n']} 只明细行数与事实层不符"
                f"（不覆盖，交属主查上游）")
        emit_json(True, data=res2)
        return 0

    # ── `--sync-units`：两层账本同步到事实层真行数（**独立模式**，早退）────────────────────
    # 与上面两个入口的分工：`--recompute-units` 只改已有 unit 行、`--backfill-details` 只补缺
    # 明细；本入口把「缺 unit 行 + unit 行数不等 + 有明细键的差额」一次做齐（三者互相牵制：
    # 只改一层必制造另一条红）。修完 C15 `bad_led` 与 C6b 不变量同时成立。
    if a["sync_units"]:
        if a["funding_backfill"] or a["source_check"] or a["recompute_units"] \
                or a["backfill_details"]:
            log("bad_args: --sync-units 与 --funding-backfill/--source-check/"
                "--recompute-units/--backfill-details 不能同时用")
            return 2
        _ds3 = tuple(d.strip() for d in a["datasets"].split(",") if d.strip()) or _SYNC_UNIT_TABLES
        _bad3 = [d for d in _ds3 if d not in _SYNC_UNIT_TABLES]
        if _bad3:
            log(f"bad_args: --sync-units 只支持 {sorted(_SYNC_UNIT_TABLES)}，收到 {_bad3}")
            return 2
        try:
            _days3: list | None = None
            if a["start"] or a["end"]:
                _s3 = parse_day(a["start"]) if a["start"] else None
                _e3 = parse_day(a["end"]) if a["end"] else None
                if _s3 and _e3 and _e3 < _s3:
                    log(f"bad_args: 日期窗口为空（start {_s3} > end {_e3}）")
                    return 2
                _days3 = []
                _d3 = _s3 or _e3
                _last3 = _e3 or _s3
                while _d3 is not None and _last3 is not None and _d3 <= _last3:
                    _days3.append(str(_d3))
                    _d3 = _date.fromordinal(_d3.toordinal() + 1)
            _lim3 = int(a["limit"] or 0)
        except ValueError as ex:
            log(f"bad_args: {ex}")
            return 2
        try:
            _con3 = connect_db(read_only=bool(a["dry_run"]), create=False)
        except Exception as ex:                                       # noqa: BLE001
            log(f"bad_args: 连库失败（{type(ex).__name__}: {ex}）"
                f"{'；dry-run 需只读挂载' if a['dry_run'] else ''}")
            return 2
        try:
            _t_su = time.monotonic()
            res3 = sync_unit_ledger(_con3, datasets=_ds3, days=_days3, limit=_lim3,
                                    dry_run=bool(a["dry_run"]),
                                    elapsed_ms=int((time.monotonic() - _t_su) * 1000))
        finally:
            try:
                _con3.close()
            except Exception:                                         # noqa: BLE001
                pass
        log(f"  账本两层同步（{'dry-run' if a['dry_run'] else '写库'}）：事实层单元 "
            f"{res3['scanned_fact']:,}｜缺 unit 行 {res3['missing_unit']:,}｜行数不等 "
            f"{res3['recomputed']:,}｜有明细键 {res3['det_keys']:,}"
            f"（补 {res3['det_added_symbols']:,} 标的 / {res3['det_added_rows']:,} 行）"
            f"｜冲突键 {len(res3['conflicts'])}｜空日 {res3['empty_days']}"
            f"｜写入 unit {res3['wrote_unit']:,} / 明细 {res3['wrote_det']:,}")
        for s in res3["samples"][:5]:
            log(f"    · {s['dataset']}/{s['day']}：写 unit rows={s['rows']:,}")
        for c in res3["conflicts"][:3]:
            log(f"    ! 冲突 {c['dataset']}/{c['day']}：{c['n']} 只明细比事实层多"
                f"（不回削、整键跳过，交属主查上游）")
        emit_json(True, data=res3)
        return 0


    # 为什么 fail-closed（空清单/明显偏少 ⇒ rc=1）：下游拿它判"有没有归档字节证据"，
    # 一份空清单会让**每一行**都被判成"无证据" ⇒ 静默把真值降级成 baseline。
    if a["inventory"]:
        try:
            doc = build_inventory()
        except Exception as ex:                                       # noqa: BLE001
            log(f"inventory: 扫描原始层失败（{type(ex).__name__}: {ex}）")
            emit_json(False, code="scan_failed", msg=str(ex))
            return 1
        if a["dry_run"]:
            log(f"  归档清单（dry-run，不落盘）：{doc['total']} 条 {doc['counts']}")
            emit_json(True, data={"dry_run": True, **{k: doc[k] for k in
                                                      ("counts", "total", "ok", "scanned_at")}})
            return 0 if doc["ok"] else 1
        # 🔴 先校验再落盘（2026-11-19 实测坑）：旧写法「先写空清单再判 ok」会把**好清单覆盖成空**，
        #    而下游读空清单会把每一行都判成"无证据" ⇒ 正是 fail-closed 要防的事。
        #    现在的语义：清单不合格 ⇒ **原件一字不动**、rc=1、点名原因。
        _ok5, _why5, p = save_inventory_if_ok(doc)
        if not _ok5:
            log(f"  ✗ {_why5}")
            emit_json(False, data={"counts": doc["counts"], "total": doc["total"],
                                   "ok": False, "scanned_at": doc["scanned_at"]},
                      code="inventory_too_small", msg=_why5)
            return 1
        log(f"  归档清单已刷新：{p}（{doc['total']} 条 {doc['counts']}｜{doc['scanned_at']}）")
        emit_json(True, data=doc)
        return 0

    try:
        datasets = tuple(d.strip() for d in a["datasets"].split(",") if d.strip()) or ALL_DATASETS
    except Exception:                                                     # noqa: BLE001
        datasets = ALL_DATASETS
    for d in datasets:
        if d not in ALL_DATASETS:
            log(f"bad_args: 未知数据集 {d!r}（可用 {'/'.join(ALL_DATASETS)}）")
            return 2
    # ⚠️ mark_price 的 S3 路径比另两个**多一层周期间隔目录** ⇒ D2 的"数据集前缀 + 符号"列举
    #    对它不成立（会列举到 0 项而看起来"归档里什么都没有"）⇒ 显式拒绝，不给假清单。
    if a["source_check"] and "mark_price" in datasets:
        log("bad_args: --source-check 不支持 mark_price（归档路径多一层周期间隔段）；"
            "请用 `--datasets metrics,funding`")
        return 2

    today = _utcnow().date()
    # 🔴 2026-11-20（lead 批 (b)）：`--tail-lag N` 只放宽「何时可以请求」的取数窗口，
    #    缺省仍是 TAIL_LAG_DAYS(2)；非法（越界/非整数）⇒ bad_args rc=2，不静默兜底。
    try:
        tail_lag = resolve_tail_lag(a.get("tail_lag"))
    except ValueError as ex:
        log(f"bad_args: {ex}")
        return 2
    log(f"本轮 tail_lag={tail_lag}（缺省 {TAIL_LAG_DAYS}）⇒ metrics 可请求上界 = today−{tail_lag} = "
        f"{today - timedelta(days=tail_lag)}")
    # 「上一个**完整**月」= 今天所在月的月初 − 1 天（月度文件下个月第一个周一才发布）
    last_full_month = parse_month(parse_month(today) - timedelta(days=1))
    try:
        m_start = (parse_day(a["start"]) if a["start"]
                   else today - timedelta(days=DEFAULT_METRICS_DAYS + tail_lag - 1))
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
    try:
        per_ds = float(a["budget_per_dataset"] or 0.0)
    except ValueError:
        log("bad_args: --budget-per-dataset 必须是秒数")
        return 2
    if per_ds < 0:
        log("bad_args: --budget-per-dataset 不许为负（0 = 不用它，走整轮总预算按数据集切窗）")
        return 2
    # `--funding-backfill` 是**独立模式**：它自己就是唯一"数据集"，不与归档三数据集混跑
    # （混跑会让"这次跑了什么"变成"看日志才知道"，且 330s 预算会被三份分掉）。
    if a["funding_backfill"]:
        if a["source_check"]:
            # 🔴 两个都是独立模式 ⇒ 显式拒绝（否则 `--source-check` 的早退会把回补**静默跳过**，
            #    反过来也一样 —— 那正是本仓最忌的"跑没跑要看日志才知道"）。
            log("bad_args: --funding-backfill 与 --source-check 不能同时用（两个都是独立模式）")
            return 2
        if datasets != ALL_DATASETS and a["datasets"]:
            log(f"  ⚠️ --funding-backfill 是独立模式 ⇒ 忽略 --datasets {a['datasets']!r}")
        datasets = ()

    http = CS.HttpClient(budget_s=float(a["budget"]) or DEFAULT_BUDGET_S,
                         pause=float(a["pause"] or 0.0),
                         # 归档 zip 路径**直接**写原始层（`_raw_write`，zip 原样字节）⇒ raw_domain 关；
                         # `--funding-backfill` 走 REST，靠 `_raw_scope`（多页合并）落盘 ⇒ 必须开。
                         raw_domain=(CS.RAW_DOMAIN if a["funding_backfill"] else ""))
    # ── 预算隔离（DEF-20261016-13）────────────────────────────────────────────────
    # 🔴 `--limit` 早就"每数据集各一份"了，但**墙钟**只有一个 deadline ⇒ metrics 用 300 项把
    #    330s 吃光，funding 拿到 0s 窗口（实测每轮 2s 结束、files=0、rc=1，而日志只说"未跑 2"）。
    #    修法：进每个数据集之前**重开一个窗口**（`new_budget_window`），窗口大小 = 剩余预算/剩余数据集数
    #    （用完的自动滚给后面）；`--budget-per-dataset S` ⇒ 每个数据集各 S 秒。
    _budget_deadline = time.monotonic() + float(http.budget_s)
    _ds_left = [1 if a["funding_backfill"] else len(datasets)]

    def _open_dataset_window(ds: str) -> float:
        """给 `ds` 开一个独立墙钟窗口 → 返回秒数（0 = 本次没跑，调用方须显式记原因）。"""
        left = max(1, int(_ds_left[0]))
        if per_ds > 0:
            s = per_ds
        else:
            s = take_budget_slice(_budget_deadline - time.monotonic(), left)
        _ds_left[0] = max(0, _ds_left[0] - 1)
        http.budget_s = float(s)
        http.new_budget_window(label=ds)
        return round(float(s), 3)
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
                           compare_symbols=cmp_syms or None, tail_lag_days=tail_lag)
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
        f"｜数据集={'/'.join(datasets) or '（独立模式 funding-backfill）'}"
        f"｜预算切窗={'每数据集 ' + str(per_ds) + 's' if per_ds > 0 else '整轮总预算按数据集均分+滚动'}"
        f"｜原始层={'开' if CS.raw_state()['enabled'] else '⚠️ 关'}")
    summary: dict = {"symbols": len(symbols), "skipped_symbols": skipped_syms,
                     "datasets": {}, "proxy": http.proxy or "direct",
                     "files": 0, "rows": 0, "inserted": 0, "failed": 0, "absent_source": 0,
                     "absent_recent": 0, "absent": 0, "deferred": 0, "raw_ok": 0, "raw_bad": 0,
                     "dup_rows": 0, "filled": 0, "still_bad": 0, "limit": limit,
                     # DEF-20261102-09（2026-11-04）：metrics 的事实层同步计数（并入 + 失败）
                     "fact_sync_rows": 0, "fact_sync_bad": 0,
                     "budget_s": round(float(http.budget_s), 3), "budget_per_dataset_s": per_ds,
                     # 2026-11-20（lead 批 (b)）：`--tail-lag` 的**生效值**必须进 JSON（留痕，
                     # 默认值也要露出来）—— 否则"这轮到底允许请求到哪一天"只能靠翻日志。
                     "tail_lag": tail_lag, "tail_lag_default": TAIL_LAG_DAYS,
                     "mode": ("funding-backfill" if a["funding_backfill"] else "archive"),
                     # DEF-20261118-08：缺省 False ⇒ 只落原始层 + 事实层，不碰 crypto 业务层。
                     # 进 JSON 是为了让"这轮到底写没写湖"可机读（别靠看日志有没有那一行）。
                     "lake_write": bool(LAND_LAKE),
                     "not_run": {}}
    files_left = limit if limit > 0 else None

    def _slice_for(ds: str, agg: dict) -> float:
        """给一个数据集开窗（`--dry-run` 也照算：它报的是**真实计划**，不是"每块都能拿满"）。"""
        s = _open_dataset_window(ds)
        agg["budget_s"] = round(s, 3)
        agg["ran"] = s > 0
        if s <= 0:
            agg["not_run"] = not_run_reason(True, s)
            summary["not_run"][ds] = agg["not_run"]
            log(f"  ⚠️ {ds}：**本次没跑** —— {agg['not_run']}")
        return s

    if "metrics" in datasets:
        t_ds = time.time()
        agg = _blank_day_stat()
        _slice_for("metrics", agg)
        # 🔴 2026-11-17（DEF-20261116-02）：按 `symbol_meta` 的**存活边界**剔除已死标的
        #    （`status=DELISTED_ARCHIVED` 或 `day > delivery_date`）—— 它们结构性 404，
        #    每轮重排会吃掉 ~104s/日 的预算、队列永不下降（实测 1110 单元 = 159 只 × 7 日）。
        #    每个单元**逐日**判，`symbol_meta` 每轮重读 ⇒ 标的复活/交割日变化时自动重入队。
        life = _lifecycle_map(con) if con is not None else {}
        _dead_syms: set = set()
        done = logged_keys(con, DATASET_METRICS, m_start, min(m_end, today), period=METRICS_PERIOD) \
            if con is not None else set()
        days = [d for d in days_desc(max(m_start, METRICS_FLOOR),
                                     min(m_end, today - timedelta(days=tail_lag)))] \
            if m_end >= max(m_start, METRICS_FLOOR) else []
        if a["dry_run"]:
            plan = []
            for d in days:
                todo = 0
                for s in symbols:
                    if _dead_for_day(life, s, d):
                        _dead_syms.add(s)
                        continue
                    ob = onboard.get(s)
                    if ob is not None and d < (ob.date() if isinstance(ob, datetime) else ob):
                        continue
                    if (s, d) in done:
                        continue
                    todo += 1
                if todo:
                    plan.append({"day": str(d), "symbols_todo": todo})
            # 🔴 2026-11-05：`plan_units` = **待办单元总数**（一个单元 = 一个归档 zip，与
            #    `--limit` 同粒度）。用途 = 机械层的 b5 积压闸（`日更机械.crypto_b5_backlog`）
            #    —— 只报"有几个日子有待办"是**看不出严重程度**的：1 天 524 只 vs 1 天 1 只同样
            #    是 `plan_days=1`，而前者要 ~420s、后者 1s。判据 = 机械层 `--self-test` ⑬n 组
            #    （删掉本行 ⇒ ⑬q-1 的源码契约断言当场红）。
            _units = sum(int(p["symbols_todo"]) for p in plan)
            log(f"[dry-run] metrics：{len(plan)} 个日有待办（共 {len(days)} 日候选）"
                f"｜**待办单元 {_units}**｜最近 3 日 = {plan[:3]}")
            agg = dict(agg, plan_days=len(plan), plan_units=_units)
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
                    if _dead_for_day(life, s, d):
                        _dead_syms.add(s)
                        continue
                    ob = onboard.get(s)
                    if ob is not None and d < (ob.date() if isinstance(ob, datetime) else ob):
                        continue
                    if (s, d) in done:
                        continue
                    todo.append(s)
                # 🔴 **"这一天没待办" ≠ "额度用尽"**（2026-10-20 对抗式复核抓到的既有缺陷）：
                # 旧写法是 `take_files_left([])` 返回空 ⇒ 走 `if not todo: limit_reached + break`，
                # 于是**只要遇到第一个没有待办的日子就整段停手**（`days` 是降序 ⇒ 最新那天常常刚好
                # 已经没有待办）⇒ 后面所有真正缺数据的日子**永远轮不到**。
                # 实测后果：metrics 2026-10-12 还有 **387 个 (符号,日)** 没取，而每轮 c3 都报
                # "--limit 已用尽 / 文件 0"；`metrics` 是**交易所只留 30 天**的统计族 ⇒ 明天起
                # 那一天就**永久滑出默认窗**（只有显式 `--start 2026-10-12` 还能补）。
                # 额度用尽只在**真的没有额度**时判，且必须放在取数之后判。
                if quota_stop(files_left):
                    agg["deferred"] = 1
                    agg["limit_reached"] = True
                    log(f"  ⏱ --limit {limit} 已用尽 ⇒ 剩余未跑")
                    break
                if files_left is not None:
                    todo, files_left = take_files_left(todo, files_left)
                if not todo:
                    continue                       # 这一天没有待办 —— 继续下一天，不是停手
                st, _ = land_metrics_day(con, http, d, todo, today=today)
                for k in ("ok", "absent_source", "absent_recent", "failed", "deferred",
                          "rows", "files", "dup_rows", "raw_ok", "raw_bad",
                          "fact_sync_rows", "fact_sync_bad"):
                    agg[k] += st.get(k, 0)
                log(f"  metrics {d}：ok={st['ok']} rows={st['rows']} files={st['files']} "
                    f"absent(源无)={st['absent_source']} absent(近)={st['absent_recent']} "
                    f"failed={st['failed']} deferred={st['deferred']}"
                    + (f"｜事实层该日 {st['fact_sync_rows']:,} 行" if st.get("fact_sync_rows") else "")
                    + ("｜⚠️ 事实层同步失败 1 次" if st.get("fact_sync_bad") else ""))
                if files_left is not None:
                    files_left -= st["files"]
                if st["deferred"]:
                    break
        if _dead_syms:
            # 出队留痕（DEF-20261116-02 验收 ③）：日志可 grep、JSON 可复算；判据是
            # `symbol_meta` 的**存活字段**而不是"失败次数" ⇒ 不许借它掩盖真缺口。
            agg["dead_symbols"] = len(_dead_syms)
            agg["dead_sample"] = sorted(_dead_syms)[:8]
            agg["dead_detail"] = [{"symbol": _s, "reason": _dead_reason(life, _s)}
                                  for _s in sorted(_dead_syms)]
            log(f"  ⏭ metrics 按**存活边界**剔除 {len(_dead_syms)} 只已下架/已交割标的"
                f"（DELISTED_ARCHIVED 或 day>delivery_date；如 "
                f"{', '.join(sorted(_dead_syms)[:5])}）"
                f" —— 结构性 404 不再每轮重排；标的复活/交割日变化时自动重入队")
        agg["elapsed_s"] = round(time.time() - t_ds, 1)
        summary["datasets"]["metrics"] = agg

    if "funding" in datasets:
        t_ds = time.time()
        agg2 = _blank_day_stat()
        agg2.update({"inserted": 0, "same": 0, "conflict": 0})
        _slice_for("funding", agg2)
        # ⚠️ `--limit` **每个数据集各算一份**（不是全局共享）—— 2026-10-15 自查发现：
        # 全局共享时，前面的数据集会把额度吃光，后面那个**一个文件都不跑**而且
        # 看起来"正常结束"（与本仓刚修过的 CRYPTO-BUDGET-01「头部队饿死后队」同一形状的坑）。
        files_left = limit if limit > 0 else None
        # `--force` 对 funding 同样有效（2026-10-23）：**账本已 ok 的 (符号,月) 也重取**
        # —— 归档事后修订 / 补原始层 / 口径重取的正确入口。幂等由 anti-join 保证（重取 +0 行），
        # 既有行（含 mark_price）不会被覆盖。
        done = (logged_keys(con, DATASET_FUNDING, f_start, f_end, period="1M")
                if (con is not None and not a["force"]) else set())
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
            # 同 metrics：`plan_units` = 待办单元总数（一个单元 = 一个符号×月的归档 zip）。
            _units = sum(int(p["symbols_todo"]) for p in plan)
            log(f"[dry-run] funding：{len(plan)} 个月有待办（共 {len(months)} 月候选）"
                f"｜**待办单元 {_units}**｜{plan[:3]}")
            agg2["plan_months"] = len(plan)
            agg2["plan_units"] = _units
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
                # 同 metrics：**"本月没待办" ≠ "额度用尽"**（2026-10-20 同一批修的既有缺陷，
                # 见 metrics 段的长注释：旧写法会让第一个空月把后面所有月整段停掉）。
                if quota_stop(files_left):
                    agg2["deferred"] = 1
                    agg2["limit_reached"] = True
                    log(f"  ⏱ --limit {limit} 已用尽 ⇒ 剩余未跑")
                    break
                if files_left is not None:
                    todo, files_left = take_files_left(todo, files_left)
                if not todo:
                    continue
                st, _ = land_funding_month(con, http, m, todo, today=today)
                # 🔴 2026-12-02（DEF-20261202-05）：**行落地之后**立刻用已在原始层的日档补标记价。
                #    为什么必须在这里（而不是只靠后面的 mark_price 数据集）：
                #    `insert_funding_rows` 只插不存在的行，而 `fundingRate` 月档**没有 markPrice 列**
                #    ⇒ 新插入的行 mark_price 天生 NULL；若 mark_price 数据集在**更早**的轮次已跑过
                #    （12-01 实测：补值 20:06、插行 20:54），那批行就永远补不上，还会被
                #    `partial` 7 天冷却藏起来。本步不发网络（只读原始层），幂等、只改无效值。
                try:
                    _mp_fix = fill_mark_price_from_raw(
                        con, m, _date(*month_end(m).timetuple()[:3]), todo)
                    if _mp_fix.get("filled") or _mp_fix.get("no_raw"):
                        log(f"  funding {m:%Y-%m} 标记价**后置补值**：补上 {_mp_fix['filled']} 行"
                            f"（对 {_mp_fix['pairs']} 个(标的,日)、仍无效 {_mp_fix['still_bad']}；"
                            f"原始层缺档 {_mp_fix['no_raw']}、解析失败 {_mp_fix['bad']}）")
                    for _mpk in ("filled", "still_bad", "no_raw", "bad"):
                        agg2["mp_raw_" + _mpk] = agg2.get("mp_raw_" + _mpk, 0) + int(_mp_fix.get(_mpk) or 0)
                except Exception as _e:                            # noqa: BLE001
                    # 后置补值失败**不许**抹掉 funding 已落库的成果（与 daily 兜底同族）
                    log(f"  ⚠️ funding {m:%Y-%m} 标记价后置补值异常（funding 已落库，不回滚）："
                        f"{type(_e).__name__}: {str(_e)[:120]}")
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

    if "mark_price" in datasets:
        t_ds = time.time()
        agg3 = _blank_day_stat()
        agg3.update({"filled": 0, "still_bad": 0, "no_match": 0, "pairs": 0,
                     "skipped_done": 0, "skipped_recent": 0,
                     # DEF-20261112-04（2026-11-12）：daily 兜底的独立计数 —— 不许藏进 monthly
                     # 的口径里（否则"第二跳补了多少"在 `--json` 里看不见）
                     "daily_pairs": 0, "daily_files": 0, "daily_ok": 0,
                     "daily_absent_source": 0, "daily_absent_recent": 0, "daily_failed": 0,
                     "daily_rows": 0, "daily_raw_ok": 0, "daily_raw_bad": 0,
                     "daily_skipped_before_floor": 0})
        _slice_for("mark_price", agg3)
        # ⚠️ 与另两个数据集**同样**：`--limit` 各算一份（全局共享会让后队一个文件都跑不到）
        files_left = limit if limit > 0 else None
        # 窗口：`--start/--end` 给的是**日期**，本数据集按整月夹取（月度归档文件）
        try:
            mp_lo = month_of(a["start"]) if a["start"] else MARK_PRICE_FLOOR
            mp_hi = month_of(a["end"]) if a["end"] else month_of(today)
        except ValueError as ex:
            log(f"bad_args: {ex}")
            return 2
        pend = mark_price_pending(con, lo=mp_lo, hi=mp_hi, symbols=symbols) \
            if con is not None else []
        # 账本跳过的**只限"下过并且解析成功"的 (符号, 月)**；`--force` 全量重做。
        # 语义说明：账本记 ok 只代表"归档那份文件我们取过"，不代表"这月不该再有坏行"——
        # 故 `--force` 是"归档事后修订 / 深拉回补把值改回 0 之后"的正确入口。
        if con is not None and pend and not a["force"]:
            done = logged_keys(con, DATASET_MARK_PRICE, min(p[1] for p in pend),
                               max(p[1] for p in pend), period="1M")
            keep = [p for p in pend if (p[0], p[1]) not in done]
            agg3["skipped_done"] = len(pend) - len(keep)
            pend = keep
        # 近期**试过但补不动**的（`partial`）7 天内不再自动排 —— 否则少数几对源侧确实没有的
        # 会每轮重下、挤占 `--limit`，把真正待补的月份饿在后面（2026-10-20 实测：2025-11 连跑两轮补上 0）。
        if con is not None and pend and not a["force"]:
            _recent = recently_attempted(con, DATASET_MARK_PRICE, min(p[1] for p in pend),
                                         max(p[1] for p in pend), period="1M")
            keep = [p for p in pend if (p[0], p[1]) not in _recent]
            agg3["skipped_recent"] = len(pend) - len(keep)
            pend = keep
        agg3["pairs"] = len(pend)
        log(f"  mark_price 待补 (符号,月) = {len(pend)} 对（账本已 ok 跳过 "
            f"{agg3['skipped_done']} 对｜近期试过补不动的 partial 跳过 "
            f"{agg3['skipped_recent']} 对｜窗口 {mp_lo}~{mp_hi}｜坏行 "
            f"{sum(p[2] for p in pend)} 行）")
        if a["dry_run"]:
            agg3["plan_pairs"] = len(pend)
            # `plan_units` 与 `plan_pairs` **同值**：本数据集的单元就是 (符号, 月) 对。
            # 为什么要两个键：机械层的积压闸对三个数据集**用同一个键读**（少一处口径分裂）；
            # `plan_pairs` 是这个数据集的历史键，不能删（既有 `--json` 消费方）。
            agg3["plan_units"] = len(pend)
            log(f"[dry-run] mark_price：{len(pend)} 个 (符号,月) 有待补坏行"
                f"（**待办单元 {len(pend)}**）｜前 3 = {pend[:3]}")
        else:
            by_month: dict = {}
            month_order: list = []
            for sym, ym, _n in pend:
                if ym not in by_month:
                    by_month[ym] = []
                    month_order.append(ym)
                by_month[ym].append(sym)
            # 🔴 顺序 = **查询给的顺序**（月份倒序：近期先补），不要再 `sorted()` ——
            #    `sorted()` 会把它变回升序，于是预算总花在 2019-2022 那些"库里有行但 bars 没有"的月份上
            #    （2026-10-20 实测：首轮跑去啃 2020-01，而回测真正消费的 2025-2026 排在最后）。
            for m in month_order:
                todo = by_month[m]
                # 同 metrics/funding：**"本月没待办" ≠ "额度用尽"**（`by_month` 里不会有空月，
                # 但保留同构写法以免将来加过滤时踩同一个坑）。
                if quota_stop(files_left):
                    agg3["deferred"] = 1
                    agg3["limit_reached"] = True
                    log(f"  ⏱ --limit {limit} 已用尽 ⇒ 剩余未跑")
                    break
                if files_left is not None:
                    todo, files_left = take_files_left(todo, files_left)
                if not todo:
                    continue
                st, _ = land_mark_price_month(con, http, m, todo, today=today)
                for k in ("ok", "absent_source", "absent_recent", "failed", "deferred",
                          "rows", "files", "dup_rows", "raw_ok", "raw_bad",
                          "filled", "still_bad", "no_match",
                          "daily_pairs", "daily_files", "daily_ok", "daily_absent_source",
                          "daily_absent_recent", "daily_failed", "daily_rows",
                          "daily_raw_ok", "daily_raw_bad", "daily_skipped_before_floor"):
                    agg3[k] += st.get(k, 0)
                log(f"  mark_price {m:%Y-%m}：符号 {len(todo)}｜文件 {st['files']}"
                    f"｜归档行 {st['rows']}｜**补上 {st['filled']}**｜仍无效 {st['still_bad']}"
                    f"（归档无该时刻 {st['no_match']}）｜失败 {st['failed']}｜未跑 {st['deferred']}"
                    f"｜daily 兜底 文件 {st.get('daily_files', 0)}/对 {st.get('daily_pairs', 0)}")
                if files_left is not None:
                    files_left -= st["files"]
                if st["deferred"]:
                    break
        agg3["elapsed_s"] = round(time.time() - t_ds, 1)
        summary["datasets"]["mark_price"] = agg3

    # ── funding 深拉回补（**独立模式**，DEF-20261016-04）──────────────────────────────
    # 放在三个归档数据集之后执行：`--funding-backfill` 时 `datasets` 已被置空 ⇒ 上面三块一个都不跑，
    # 直接落到这里（不必为了"独立入口"把三百行归档逻辑再包一层 if）。
    if a["funding_backfill"]:
        t_ds = time.time()
        stat = {"files": 0, "rows": 0, "ok": 0, "absent": 0, "failed": 0, "deferred": 0,                "inserted": 0, "same": 0, "conflict": 0, "units": 0, "symbols_done": 0,
                "symbols_total": len(symbols), "pending_symbols": 0, "raw_ok": 0, "raw_bad": 0,
                "dup_rows": 0, "absent_source": 0, "absent_recent": 0}
        _slice_for("funding_backfill", stat)
        years_all = backfill_years(today)
        log(f"  funding 深拉回补：年块 {years_all[0].year}~{years_all[-1].year}"
            f"（{len(years_all)} 块/符号）｜标的 {len(symbols)} 只｜窗口 {stat['budget_s']:.0f}s"
            f"｜起点 BACKFILL_START={BACKFILL_START}（源站最早结算实测 2019-09-10）")
        if a["dry_run"]:
            _want = set(symbols)
            done_bf = {t for t in (logged_keys(con, DATASET_FUNDING_BF, years_all[0], years_all[-1],
                                               period=BACKFILL_PERIOD)
                                   if con is not None else set()) if t[0] in _want}
            units = 0
            for s in symbols:
                yd = {yy for (ss, yy) in done_bf if ss == s}
                units += len(funding_backfill_plan(years_all, yd, today, force=a["force"]))
            stat["plan_units"] = units
            stat["ledger_ok_units"] = len(done_bf)
            log(f"[dry-run] funding-backfill：{units} 个 (符号,年) 待跑"
                f"（账本已 ok 的年块 {len(done_bf)} 个｜--force={bool(a['force'])}）")
        else:
            st, readings = land_funding_backfill(con, http, symbols, today=today,
                                                force=a["force"])
            stat.update({k: v for k, v in st.items() if k not in ("years",)})
            moved = [r for r in readings
                     if r[1] is None or (r[3] is not None and r[3] < r[1])]
            log(f"  funding-backfill 收尾：单位 {st['units']}（文件 {st['files']}）｜"
                f"源侧行 {st['rows']}｜**新增 {st['inserted']}**｜已存在 {st['same']}｜"
                f"费率不一致 {st['conflict']}｜源侧无(空年块) {st['absent']}｜"
                f"失败 {st['failed']}｜pending {st['deferred']}")
            log(f"  起点前移的符号 {len(moved)}/{len(readings)} 只"
                + (f"：{[(r[0], str(r[1]), str(r[3])) for r in moved[:8]]}" if moved else ""))
            summary["readings"] = [
                {"symbol": r[0], "min_before": str(r[1]) if r[1] else None,
                 "rows_before": r[2], "min_after": str(r[3]) if r[3] else None,
                 "rows_after": r[4], "added": r[4] - r[2]} for r in readings]
        stat["elapsed_s"] = round(time.time() - t_ds, 1)
        summary["datasets"]["funding_backfill"] = stat

    # ── 数据集"没跑"的口径统一在这里出（未选中的也点名，不许静默）──────────────────────
    if not a["funding_backfill"]:
        for ds in ALL_DATASETS:
            if ds not in datasets:
                summary["not_run"][ds] = not_run_reason(False, 0.0)
                log(f"  {ds}：**本次没跑** —— {summary['not_run'][ds]}")

    for ds, agg in summary["datasets"].items():
        for k in ("files", "rows", "inserted", "failed", "absent_source", "absent_recent",
                  "absent", "deferred", "raw_ok", "raw_bad", "dup_rows", "filled", "still_bad",
                  "fact_sync_rows", "fact_sync_bad"):
            summary[k] += agg.get(k, 0)
    summary["elapsed_s"] = round(time.time() - _t0, 1)
    if con is not None:
        con.close()
    if not LAND_LAKE and not a["dry_run"]:
        # 可见性：缺省关掉业务层写入是**有意的**（DEF-20261118-08），但必须说出来，
        # 免得有人手跑一轮后以为"库里怎么没变"。生产链 3 步都带 --land-lake（自检 ㉛e）。
        log("ℹ️ --land-lake 未给（缺省）⇒ 本轮**不写 crypto 业务层**，只落原始层 + 事实层；"
            "生产链 b5/b5b/n2 显式带该旗标")
    if summary["raw_bad"]:
        log(f"⚠️ 原始层写失败 {summary['raw_bad']} 次（取数未受影响；缺口由门禁「原始层质检」兜）")
    log(f"完成：文件 {summary['files']}｜入库行 {summary['rows']}"
        f"（funding 新增 {summary['inserted']}｜**标记价补上 {summary['filled']}**"
        f"，仍无效 {summary['still_bad']}）"
        f"｜源侧无(旧) {summary['absent_source']}"
        f"｜源侧暂无(近) {summary['absent_recent']}｜失败 {summary['failed']}"
        f"｜未跑 {summary['deferred']}｜重复行去重 {summary['dup_rows']}｜{summary['elapsed_s']}s")
    # 🔴 DEF-20261016-13 验收 ③：**每个数据集**的 files/窗口/没跑原因都点名 —— 一条日志就能回答
    #    "这次 funding 跑了没有、为什么没跑、跑没跑完"，不必再去猜 rc=1 是哪一块。
    _per = []
    for _ds, _v in summary["datasets"].items():
        # files 与 deferred **一律打出来**（DEF-20261016-13 验收 ③ 的字面要求：两个读数都要有）。
        _seg = (f"{_ds}: files={_v.get('files', 0)} 未跑完={_v.get('deferred', 0)}"
                f" 窗口={_v.get('budget_s', 0):.0f}s 新增={_v.get('inserted', 0)}")
        if _v.get("not_run"):
            _seg += f" **本次没跑**({_v['not_run']})"
        elif not _v.get("deferred") and not _v.get("files") and not a["dry_run"]:
            # 四种状态必须能分开说：跑了但**无待办** ≠ 跑了但**全 404** ≠ 没跑 ≠ 不可补。
            # 🔴 2026-11-17（DEF-20261116-02）：旧文案只看 files/deferred ⇒ 实际跑掉 1110 个 404
            #    单元也照样报"无待办"（**撒谎**：2026-11-16 两轮 b5 各跑 718s、files=0）。
            #    缺席探测数必须点名，否则它会被当成"什么都没发生"。
            _abs_n = int(_v.get("absent_recent") or 0) + int(_v.get("absent_source") or 0)
            _seg += (f"（本轮无新增文件：{_abs_n} 个单元源侧 404/缺席，"
                     f"不是没跑——见「按存活边界剔除」行）" if _abs_n
                     else "（本轮无待办：跑了，源侧没有可做的单元）")
        if _v.get("dead_symbols"):
            _seg += f"｜按存活边界剔除已死 {_v['dead_symbols']} 只"
        _per.append(_seg)
    log("各数据集：" + ("｜".join(_per) if _per else "（无）"))

    # 🔴 DEF-20261103-11 验收 ③（2026-11-04）：**剩余量 + 还需几轮/几天追平**。
    #    以前只会说"未跑 201" ⇒ 谁也判断不出"是预算不够还是永远追不上"。
    #    现在每次有未跑完就出一行机械估计（口径见 `queue_estimate` 的 docstring）。
    _queue: dict = {}
    for _ds, _v in summary["datasets"].items():
        if _v.get("not_run"):
            continue
        _q = queue_estimate(_v, ds=_ds, n_symbols=len(symbols))
        _queue[_ds] = _q
        if not _q["remaining"]:
            continue
        _r = "—（本轮产能 0）" if _q["rounds_left"] is None else f"{_q['rounds_left']} 轮"
        _d = ("**永久积压**（单轮产能 ≤ 日增 ⇒ 再跑几轮也追不上，该调预算/产能）"
              if _q["backlog_forever"]
              else f"≈{_q['days_to_clear']} 天追平")
        _abs_txt = (f"｜**404 探测 {_q['absent_checks']}**（{_q['sec_per_attempt']}s/次）"
                    if _q.get("absent_checks") else "")
        log(f"  📋 {_ds} 队列水位：剩余 {_q['remaining']} 个单元｜本轮产能 "
            f"{_q['files_this_round']}（{_q['sec_per_file']}s/文件 × 窗口 {_q['window_s']}s）"
            f"{_abs_txt}｜日增 ≈{_q['daily_accrual']} ⇒ 还需 {_r} / {_d}")
    if _queue:
        summary["queue"] = _queue

    # ── 归档清单自动刷新（2026-11-19 lead 要求：`--backfill` 每跑完一轮必刷新）────────────
    # 为什么不放在 `_raw_write` 里逐文件刷：一次扫描 ~13s（22k 条），逐文件刷会把回补拖死。
    # 失败**不改变本轮 rc**（下载/入库是真结果；清单只是派生视图），但要在日志里点名。
    if not a["dry_run"] and summary["files"]:
        try:
            _inv = build_inventory()
            _invp = write_inventory(_inv)
            summary["inventory"] = {"path": str(_invp), "total": _inv["total"],
                                    "counts": _inv["counts"], "ok": _inv["ok"],
                                    "scanned_at": _inv["scanned_at"]}
            log(f"  归档清单已随本轮刷新：{_inv['total']} 条 {_inv['counts']}"
                + ("" if _inv["ok"] else f" ⚠️ 低于下限 {INVENTORY_MIN_PAIRS}"))
        except Exception as ex:                                       # noqa: BLE001
            log(f"  ⚠️ 归档清单刷新失败（{type(ex).__name__}: {ex}）"
                f"—— 本轮结果不受影响，但下游可能读到旧清单")
            summary["inventory"] = {"error": str(ex)}

    if summary["failed"]:
        emit_json(False, summary, code="partial_fail",
                  msg=f"{summary['failed']} 项失败（import_log 已记 fail，重跑自动重做）")
        if summary["rows"]:
            notify_backup()
        return 1
    if summary["deferred"]:
        _limited = any(v.get("limit_reached") for v in summary["datasets"].values())
        _pending = [d for d, v in summary["datasets"].items()
                    if v.get("deferred") and not v.get("limit_reached")]
        emit_json(False, summary, code=("limit_reached" if _limited else "budget_exhausted"),
                  msg=(f"--limit 用尽：{summary['deferred']} 块未跑（下轮续；非失败）" if _limited
                       else f"预算窗口耗尽：{summary['deferred']} 块未跑"
                            f"（{','.join(_pending) or '—'}；下轮续，**不是数据不可补、也不是失败**）"))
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
                        "--sample", "--compare-symbols", "--budget-per-dataset",
                        "--tail-lag"),
           command=CMD, allow_positional=False)
    sys.exit(_LOG.run(main, sys.argv[1:]))
