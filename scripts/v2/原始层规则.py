# -*- coding: utf-8 -*-
r"""原始层覆盖规则（配置正本）—— "某个 lake 表的日子，原始层该有什么文件"。

为什么要有这个文件
==================
判据（`质检\原始层质检.py`）与补拉任务（`scripts\v2\补拉原始层.py`）都要回答同一个问题：
**"lake 里有数据的那一天，原始层该有哪些文件？"** —— 这个映射是**域特有的知识**，
写死在代码里会让"加一个域"变成"改两个脚本"。所以单独成配置。

字段
====
    key         lake 注册表的键（biz/fin/idx/pools/ind/crypto/ann/rep），"" 表示不查 lake
    table       要对照的表（视图也行）
    date_col    该表的"日"列（用于按日列出 lake 有数据的日子）
    lake_since  只从这个日期起要求原始层有文件（**存量不补** ⇒ 早于它的不算缺口）
                · `None` = 从该表最早日开始要求（慎用：会把历史存量全算缺口）
                · 字符串 YYYY-MM-DD = 硬起点
                · "@INIT" = 用「已接受缺口」账本里的 `init_date`（推荐）
    ident_lag   原始层文件的 ident 模板（按 lake 的一行推导）；`None` = 只判"该日有文件"
    spec        说明（给人读，会在 FAIL 明细里带出来）
    known       已知/已接受的缺口（登记在 `_state\原始层\已接受缺口.json`，补拉修好后要清）

⚠️ **不许为了让判据变绿而放宽这里** —— 放宽 = 静默降级，是本仓铁律禁的。
   真有不补的存量，登记进「已接受缺口」账本并写理由。
"""
from __future__ import annotations

#: lake 表 → 原始层覆盖规则
RULES: list[dict] = [
    # ── A 股分钟（2026-10-14 登记）：**窗口制源**，一个响应覆盖多日 ──────────────
    #
    # 背景（2026-10-13 深度审查 F3，high）：本域在 `原始层.py` 的 DOMAINS 与
    #    `补拉原始层.py` 的 DAY_KEYED 里**都有声明**，但规则表四处全无、分钟主链**零调用**
    #    ⇒ 原始层目录都不存在，而门禁「原始层质检」的域集合**从本表推导**
    #    ⇒ **结构上永远判不到它、一路 PASS**（假绿）。写入侧 2026-10-14 已接
    #    （`分钟腾讯日更.py::_raw_land`），本条补上判据侧，闭环才算完成。
    #
    # ⚠️ 与 fut 同语义：腾讯 mkline m1 每次固定回 **800 根 ≈ 3.3 个交易日** ⇒ 原始层的
    #    自然键是「**请求日** × ts_code」。实测落法 = 响应里**实际取到 bar 的交易日**各落一份
    #    （2026-10-14 首日实测 = 4 个目录：10-08/09/12/13）。
    #    与 `lake_since` 配合即可覆盖完整：日更天天跑 ⇒ 每个交易日都会成为"被覆盖日"。
    # ⚠️ **存量不补**：腾讯只回 ~3.3 日 ⇒ 上线日之前的分钟历史**永远拿不到源字节**
    #    （物理不可再生，非本仓缺陷）⇒ `@INIT` = 2026-10-14，且已在
    #    `_state\判据\已知异常.json` 登记为 known。
    # ⚠️ 备用通道（东财）侧**尚未接 sink** ⇒ 逐码降级那天的该只票没有原始层；
    #    缺口由本规则判出（RW-1 按 (交易日 × ts_code) 细判）⇒ 不会静默。
    {
        "name": "biz.minute_1_adj",
        "domain": "ashare_minute",
        "key": "biz",
        "table": "minute_1_adj",
        "date_col": "trade_time",       # TIMESTAMP 列（lake_days 会归一化到 YYYY-MM-DD）
        "lake_since": "@INIT",
        "id_col": "ts_code",
        "ident_lag": "{ts_code}",
        "spec": "每个有分钟 K 线的 (交易日 × ts_code) 都该有原始层文件（窗口制源，一个响应覆盖 3~4 日）",
    },
    # ── 期货：**窗口制源**，一个响应覆盖多日 ──────────────────────────────────
    #
    # ⚠️ 与其它域**语义不同**：新浪分钟端点每次固定返回最近 1023 根（1m≈4 交易日、
    #    60m≈9 个月），**一个响应同时覆盖很多交易日**，且根数不随请求参数变。
    #    原始层的自然键因此是「**请求日** × 合约」，不是「被覆盖的交易日」——
    #    逐交易日对照会要求把同一份响应在几百个日期目录下复制一份（首版实测 60m 会
    #    产生 ~7,700 份重复文件），既无信息量又把快照备份撑爆。
    #    ⚠️ 但**每期货合约**在 lake 里有数据的日子仍必须有原始层（RW-1 细判按 symbol 逐日），
    #       因为日更窗口是"最近 3 个交易日"，每个被落地的交易日都会各写一份。
    {
        "name": "fut.kline",
        "domain": "fut",
        "key": "fut",
        "table": "fut_kline",
        "date_col": "trading_day",      # 夜盘归下一交易日后的交易日列
        "lake_since": "@INIT",
        "id_col": "symbol",
        "ident_lag": "{symbol}",
        "spec": "每个有 K 线的 (交易日 × 合约) 都该有原始层文件（窗口制源，同日多周期合并为一份）",
    },
    # 合约清单（2026-10-13 登记）：**全量快照表**（每次覆盖写 852 行）⇒ 拿 `updated_at`
    # （写入时刻）判"哪天刷新过"。⚠️ 首次登记时**空转**（报 "lake 0 天"），根因不在本规则，
    # 而在 `原始层质检.lake_days` 对 **TIMESTAMP 列**的归一化（时间部分没去掉，与目录名对不上）
    # —— 已修（把 `updated_at` 并入 strftime 分支）。
    # ⚠️ `ident_lag=None`：原始层是 `contracts_<market>`（6 家交易所各一份），lake 行里只有
    #    `exch`（SHFE/DCE/…）推不出 market 号 ⇒ **只判"该日有文件"**，不逐 ident 核；
    #    字节层由 RW-2 覆盖（实测 116 份抽样 0 不符）。
    # 背景：这份接线原先**没把 sink 传给 `em_list`** ⇒ 原始层一份都不落（2026-10-13 修）。
    {
        "name": "fut.contract",
        "domain": "fut",
        "key": "fut",
        "table": "fut_contract",
        "date_col": "updated_at",
        "lake_since": "@INIT",
        "id_col": None,
        "ident_lag": None,
        "spec": "合约清单刷新的那天，原始层该有 contracts_* 文件（ident 按 market 分 6 份）",
    },
    # ── 加密：源窗口最紧（OI/多空/主动买卖 30 天），P0 ──────────────────────
    {
        "name": "crypto.kline",
        "domain": "crypto",
        "key": "crypto",
        "table": "kline",
        "date_col": "trade_date",       # 不存在时回落到 CAST(ts AS DATE)
        "lake_since": "@INIT",
        "ident_lag": "{symbol}.klines",
        "spec": "每个有 K 线的 (UTC 日 × 标的) 都该有原始层文件",
    },
    {
        "name": "crypto.funding",
        "domain": "crypto",
        "key": "crypto",
        "table": "funding",
        "date_col": "",                 # 用 CAST(funding_time AS DATE)
        "lake_since": "@INIT",
        "ident_lag": "{symbol}.funding",
        "spec": "每个有资金费的 (UTC 日 × 标的) 都该有原始层文件",
    },
    # ── 公告：按 ann_date（源分组日）────────────────────────────────────────
    {
        "name": "ann.master",
        "domain": "ann",
        "key": "ann",
        "table": "ann_master",
        "date_col": "ann_date",
        "lake_since": "@INIT",
        # 一天内的多页合并成一份；若实现按页分文件，这里要改成前缀匹配（见 质检 的 glob 支持）
        "ident_lag": "ann_{ann_date}*",
        "spec": "每个有公告的 (ann_date) 都该有原始层响应文件",
    },
    # ── 研报：按 pub_date（发布日）──────────────────────────────────────────
    {
        "name": "rep.master",
        "domain": "rep",
        "key": "rep",
        "table": "rep_master",
        "date_col": "pub_date",
        "lake_since": "@INIT",
        "ident_lag": "rep_{pub_date}*",
        "spec": "每个有研报的 (pub_date) 都该有原始层响应文件（qType 可多份）",
    },
    # ── 指数日线（2026-10-18 登记，P0-1）：窗口制源，目录日 = 响应最新交易日 ────────
    #
    # 背景：`fact/index_day` 是 `ducklake_idx` 的**唯一上游**，而 `指数日线腾讯.py`
    #   此前**未接原始层** ⇒ 事实层自身不可重建（J3 验收缺口；门禁第 46 域抓到）。
    #   写入侧 2026-10-18 接（`指数日线腾讯.py::_raw_land`），本条补**判据侧**，闭环才算完成。
    # ⚠️ `lake_since` 用**硬起点**而非 `@INIT`：接入前（10-13~10-16）的窗口响应**拿不回来**
    #    （源侧不提供"历史某天的窗口快照"，物理不可再生）⇒ 从接入后第一个交易日 2026-10-19
    #    起才要求。这不是放宽判据，而是把"从哪天起有承诺"写明（用 `@INIT`=10-13 会把 4 天
    #    算成永久缺口，而那不是"我们没取"，是"那时还没接"）。
    {
        "name": "idx.day",
        "domain": "index",
        "key": "idx",
        "table": "idx_day",
        "date_col": "trade_date",
        "lake_since": "2026-10-19",
        "id_col": "ts_code",
        "ident_lag": "{ts_code}.day.*",
        "spec": "每个有指数日线的交易日，原始层该有该日窗口响应（自然键 ts_code.day.<窗口>）",
    },
    # ── ETF 日线（2026-10-18 登记，A-02）：窗口制源；**事实层不在 lake 里** ──────────
    #
    # 背景（2026-10-18 数据层审查 A-02，high）：`原始层.py::DOMAINS` 与**本表**此前都没有
    #   `etf` ⇒ `ETF日更.py` 全链**零调用**原始层 ⇒ 腾讯 fqkline 的源原样字节一份不落。
    #   后果不是"少存一份"：ETF 的份额折算/分红是**按 qfq/bfq 近端 200 根窗口**判出来的
    #   （见 `ETF日更.py` 文件头复权段），口径一旦判错**没有字节可重放** ——
    #   本仓已有同型事故（588200 一天 −61.9%）。三层架构铁律 3b 正是为此立的。
    #
    # ⚠️ 为什么 `key=""` 而**不是**逐日在 lake 上比：ETF 事实层
    #   （`D:\A-data\fact\etf\etf_day\*.parquet`）**不在任何 lake 里**（9 个 lake 无 etf）
    #   ⇒ `check_rw1` 的逐日对照无从取"lake 侧日集合"，与 `xdxr.events` 同族。
    #   它**不因此就没有逐日判据** —— 对照源换成事实层 parquet 自身，判据在
    #   `原始层质检.py::etf_check()`（RW-1c，与 `gpcw_check` 同款"专用判据"安排）。
    #   `period_keyed=True` 在这里的语义是"**本表不做逐日对照**"，不是"该域按批组织"。
    #
    # ⚠️ `lake_since` 用**硬起点**而非 `@INIT`：接入前（10-13~10-16）的窗口响应
    #   **拿不回来**（源只提供"最近 260 根"，不提供"历史某天的窗口快照"，物理不可再生）
    #   ⇒ 从接入后第一个交易日 2026-10-19 起才要求有承诺。这不是放宽判据，而是把
    #   "从哪天起有承诺"写明（与 `idx.day` 同一口径、同一理由）。
    {
        "name": "etf.day",
        "domain": "etf",
        "key": "",
        "table": "",
        "date_col": "",
        "lake_since": "2026-10-19",
        "id_col": "ts_code",
        "ident_lag": "{ts_code}.day.*",     # bfq/qfq 各一份 + 窗口后缀 ⇒ 前缀匹配
        "period_keyed": True,               # ⚠️ 语义="本表不逐日比 lake"（见上）
        "note": "事实层不在 lake ⇒ 逐日判据走 etf_check()（对照 fact/etf/etf_day 自身）",
        "spec": "每个有 ETF 日线的 (交易日 × ts_code) 都该有该日窗口响应（自然键 "
                "ts_code.day.<fq>.<请求窗口>；bfq=价量源、qfq=复权事件检测源）",
    },
    # ── 东财：**只登记日频四族**（2026-10-13，B 路接入后补）────────────────
    #
    # ⚠️ 窗口族（em_lockup / em_holder / em_dividend）**刻意不登记**：它们的日期列是
    #    `free_date`（解禁日）/`end_date`（报告期末）/`ex_date`（除权日），**不是请求日**，
    #    且落地时目录用的是"请求日"⇒ 拿这些列逐日对照会**一片假红**。
    #    正确做法是等"非日频维度判据"（见 `原始层质检.py` 的 RW-1b），本轮先不登记。
    # 东财原始层的 ident = `<dataset>`（日已在目录上；跨日批次无唯一数据日）。
    # ⚠️ `fresh_tol_days` 显式放宽到 5：源侧**发布有延迟**（两融 T+1、10-12 是周一
    #    则最新交易日 10-12 而 margin 只到 10-09 = 落后 3 天，属**正常**不是缺陷）。
    #    不显式写明就会被判成"告警"，而**长期误报会训练人忽略告警**（总纲 §7 明列此教训）。
    *[
        {
            "name": f"eastmoney.{ds}",
            "domain": "eastmoney",
            "key": "biz",
            "table": table,
            "date_col": "trade_date",
            # 东财是有账本的（em_import_log），但窗口语义复杂 ⇒ 与别的域一样按上线日起算
            "lake_since": "@INIT",
            "ident_lag": f"{ds}",
            "fresh_tol_days": 5,
            "spec": f"每个有 {ds} 数据的交易日都该有原始层响应文件（ident={ds}）",
        }
        for ds, table in (("margin", "em_margin"), ("lhb", "em_lhb"),
                          ("block", "em_block"), ("valuation", "em_valuation"))
    ],
    # ── 股票池：规则 SQL 快照（2026-10-13，B 路接入后补）────────────────────
    # ⚠️ **非日频**：按 `updated_at` 日组织（SQL 变更才新增一份，不覆盖）。
    #    目录键是 `updated_at` 的日，与"每天都要有一份"无关 ⇒ 判据只能看"最新快照够不够新"。
    {
        "name": "pool.rules",
        "domain": "pool",
        "key": "",
        "table": "",
        "date_col": "",
        "lake_since": "@INIT",
        "ident_lag": "rules_*",          # 池名不定 ⇒ 用前缀
        "period_keyed": True,            # ⚠️ 标记"非日频"：check_rw1 只做存在性与新鲜度
        "spec": "规则池的 rule_sql 快照（权威来源 = ducklake_pools.pools.rule_sql）",
    },
    # ── 除权除息事件（2026-10-18 登记，P0-2）：**请求日制**，非日频 ────────────────
    #
    # 为什么要登记（门禁「可信度」G3 抓出来的）：`原始层.py::DOMAINS` 里加了 `xdxr` 域，
    #   但规则表没登记 ⇒ G3 判红「声明在役但规则表未登记 ⇒ 判据结构上永远判不到它」。
    #   这正是那条判据该干的事：**加域不加规则 = 该域永远没人管**。
    # ⚠️ 为什么是 `period_keyed` 而不是日频：一次 `get_xdxr_info` 返回该标的**全历史**事件，
    #   源侧不提供"历史某天的快照" ⇒ 目录日 = 取数当天，与 `fact/xdxr` 的事件日**不对应**
    #   ⇒ 逐日比会一片假红。这里只判**存在性 + 新鲜度**。
    # ⚠️ `key=""`：`fact/xdxr` 是**事实层 parquet、不在 lake 里** ⇒ 无从查 lake 日集合。
    {
        "name": "xdxr.events",
        "domain": "xdxr",
        "key": "",
        "table": "",
        "date_col": "",
        "lake_since": "@INIT",
        "ident_lag": "*",               # ts_code 不定 ⇒ 通配（存在性判据只需前缀）
        "period_keyed": True,
        "spec": "除权除息事件的源响应体（请求日制；fact/xdxr + fact/adj_factor 的重建输入）",
    },
]

#: 非日频域（目录键不是"每天一个"）：判据只做**存在性 + 新鲜度**，不做逐日覆盖。
#: ⚠️ gpcw 的目录键是**报告期**（`2026-06-30`），拿它当交易日逐日比对会一片假红；
#:    它的正确判据是"每个 lake 有数据的**期**都该有 zip"（见 `原始层质检.gpcw_check`）。
NON_DAILY_DOMAINS: dict[str, str] = {
    "gpcw": "目录键 = 报告期（20260630→2026-06-30），不是运行日/交易日",
    "pool": "目录键 = 规则 SQL 的 updated_at（变更才新增），不是日频",
}

#: 各域的"原始层从哪天起算"（首次上线日；`@INIT` 会落进已接受缺口账本的 init_date）
#: 语义：**这一条是为了"存量不补"** —— 上线日之前的历史一律不要求原始层。
INIT_HINT: dict[str, str] = {
    # A 股分钟（2026-10-14 接入写入侧 + 登记规则）：腾讯 m1 只回 ~3.3 交易日
    # ⇒ 上线日之前的分钟历史**物理不可再生**（已在 _state\判据\已知异常.json 登记为 known）。
    "ashare_minute": "2026-10-14",
    "crypto": "2026-10-13",
    "ann": "2026-10-13",
    "rep": "2026-10-13",
    "eastmoney": "2026-10-13",
    "industry": "2026-10-13",
    "gpcw": "2026-10-13",
    "pool": "2026-10-13",
    "fut": "2026-10-13",
    # ETF（2026-10-18 接入写入侧 + 登记规则）：腾讯 fqkline 只回"最近 260 根"
    # ⇒ 接入前的窗口字节**物理不可再生**（与 index 同口径）。
    "etf": "2026-10-19",
    "index": "2026-10-19",
}

#: 补拉任务的每域预算（秒）与回看天数（避免凌晨跑不完）
#: ⚠️ `lookback_days` **不做上限**（不像判据用 init_date 卡存量）：补拉的职责就是把
#:    历史缺口逐轮回填。公告域例外 —— 老板 2026-10-13 明确**存量不补**（见 NEVER_BACKFILL）。
LIMITS: dict[str, dict] = {
    # 加密：528 只 × 6 周期 × 多数据集 ⇒ 单晚跑不完是**正常**的（账本按 symbol×freq 记，
    # 下一晚自动续；这也是为什么 rc=1 不算编排失败，见 补拉原始层.ACCEPT_RC）。
    # ⚠️ 这里的 6 = **本域三条命令的 `--freqs` 并集**（`1d,1h` + `1m,5m,15m,30m`），**不含 4h/8h**
    #    —— 那两档由缺省集小时日更维护（2026-10-17 起，见 `.agents\docs\加密域数据源与完整性.md` §16），
    #    **别把它与 `DEFAULT_FREQS` 的档数（8）混为一谈**（一个"补拉清单"、一个"日更缺省集"）。
    # ⚠️ `budget_s` 要 ≥ 该域各命令 `timeout_s` 之和（现在 950+1300+1000=3250）——
    #    否则后面的命令会被"域总预算用尽"提前掐掉（这正是统计类一直没更新的机制）。
    "crypto": {"budget_s": 3300, "lookback_days": 30},
    # 公告：源限流敏感（2.5s/页 稳、1.1s 连发约 6 次即 504）。
    # ⚠️ 实测（2026-10-13）：**显式窗口重拉一天 ≈ 300s**（含 101 篇正文 md）⇒ 窗口天数
    #    必须小（否则一晚跑不完）：7 天 ≈ 35 分钟，配合 3600s 预算。
    "ann": {"budget_s": 3600, "lookback_days": 7},
    "rep": {"budget_s": 900, "lookback_days": 14},
    "eastmoney": {"budget_s": 900, "lookback_days": 30},
    "industry": {"budget_s": 300, "lookback_days": 30},
    "gpcw": {"budget_s": 900, "lookback_days": 400},
    "pool": {"budget_s": 300, "lookback_days": 400},
    # 期货：源窗口最紧的也是 1 分钟（≈4 交易日）⇒ 回看天数给 10 够用；
    # ⚠️ 本轮日更落地 49 个 symbol × 6 周期 ≈ 88s，回补窗口放大后要留足预算。
    "fut": {"budget_s": 1200, "lookback_days": 10},
    # 指数日线（2026-10-18 接入）：请求日制、19 只 ≈ 25s ⇒ 小预算即可；
    # `lookback_days=1` 是**语义**（每晚重跑一次取最新），不是"只回看一天"。
    "index": {"budget_s": 300, "lookback_days": 1},
    # ETF 日线（2026-10-18 接入）：同样**窗口制源**（腾讯 fqkline 近端 260 根 ≈ 1 年）；
    # `lookback_days=1` 也是**语义**（每晚重跑一次取最新），不是"只回看一天"。
    # 预算按实测给宽：2515 只 × 2 请求（bfq+qfq）× 0.2s 礼貌间隔 / 8 并发 ≈ 2 分钟级，
    # 但源侧抖时会重试换节点 ⇒ 留 1800s（该域不吃 catalog 写锁，与别的域互不阻塞）。
    "etf": {"budget_s": 1800, "lookback_days": 1},
}

#: 每域的补拉入口（**复用各域已有的补漏命令**，不另写拉取逻辑）。
#: 占位符：{PY} / {DAYS} / {END} / {START}（由 补拉原始层.py 填）。
#: 语义 = "把最近 {DAYS} 天的缺口重做一遍"；这些命令都自带幂等（账本/缺口判定）。
BACKFILL: dict[str, dict] = {
    # 加密：⚠️ 必须带 --symbols all（缺省只有 10 只主流币，日更踩过这个坑）
    # ⚠️ **必须带显式 --start/--end**（2026-10-13 实测）：脚本缺省只补"最近 3 个 UTC 日"，
    #    而存量缺口（10-05~10-10 的 518 只）比 3 天更早 ⇒ 只靠缺省**永远补不上**。
    # 🔴 **必须按数据集拆成多条命令**（2026-10-13 第二轮实测）：脚本按 `ALL_DATASETS`
    #    顺序串行跑，**kline 会吃光预算** ⇒ 后面的 open_interest/long_short/taker_ratio
    #    **永远轮不到**（实测它们停在 10-12 没动，而 kline 补到 434/528）。
    #    拆开后每条独立计时 ⇒ 统计类（小、快）先跑完，kline（大）尽力而为。
    # ⚠️ 每条的 `timeout_s` 之和 = 该域总上限（凌晨窗口）；超时的留给下一晚（幂等续跑）。
    "crypto": {
        "cmds": [
            # ① 统计类三兄弟：源侧**只保留最近 30 天** ⇒ 过期不可再生，最优先。
            # ⚠️ 它们**每个标的要单独请求**（不是一次全量）：实测 525 只 × 3 数据集
            #    在 240s 内跑不完（`open_interest` 先跑完，`long_short`/`taker_ratio`
            #    全超预算 ⇒ ok=0 failed=525）。故预算给到 900s，跑不完下一晚续（幂等）。
            {"cmd": ["{PY}", r"scripts\v2\落地\加密日更.py", "--symbols", "all",
                     "--datasets", "open_interest,long_short,taker_ratio",
                     "--start", "{START}", "--end", "{END}", "--budget", "900",
                     "--pause", "0.15"],
             "timeout_s": 950,
             "note": "统计三兄弟（源侧只留 30 天，过期不可再生；每标的单独请求，较慢）"},
            # ② 日线/小时线：体量最小、对研究最有用
            {"cmd": ["{PY}", r"scripts\v2\落地\加密日更.py", "--symbols", "all",
                     "--freqs", "1d,1h", "--datasets", "kline,funding",
                     "--start", "{START}", "--end", "{END}", "--budget", "1200",
                     "--pause", "0.15"],
             "timeout_s": 1300,
             "note": "1d+1h K 线与资金费（体量小、研究最常用）"},
            # ③ 分钟线：体量最大（4000 万行级）⇒ 最后跑，跑不完下一晚续
            {"cmd": ["{PY}", r"scripts\v2\落地\加密日更.py", "--symbols", "all",
                     "--freqs", "1m,5m,15m,30m", "--datasets", "kline",
                     "--start", "{START}", "--end", "{END}", "--budget", "900",
                     "--pause", "0.15"],
             "timeout_s": 1000,
             "note": "分钟线（最大头；跑不完下一晚续）"},
        ],
        "note": "按数据集拆三条（否则 kline 吃光预算、统计类永远轮不到）",
    },
    "ann": {
        # ⚠️ **不能用 `--补漏`**（2026-10-13 实测）：它 `忽略传入的窗口`（`公告日更.py:1170`），
        #    会遍历账本里**全部**非 ok 的日子 —— 跨整段历史 ⇒ 每轮必然超时。
        #    老板明确"存量不补" ⇒ 用**显式窗口**只重做最近 N 天（幂等：窗口内已 ok 的日子会跳过）。
        "cmd": ["{PY}", r"scripts\v2\落地\公告日更.py", "--起", "{START8}", "--止", "{END8}"],
        "note": "只做最近 N 天的显式窗口；存量历史按老板指示**永久不补**",
    },
    "rep": {
        "cmd": ["{PY}", r"scripts\v2\落地\研报日更.py", "--补漏"],
        "note": "补最近 14 天账本非 ok 的日子",
    },
    "eastmoney": {
        # ⚠️ 该脚本**不支持 `--dataset all`**（实测 rc=2 bad_args）⇒ 七个数据集逐条跑。
        # 顺序按"对研究有用 + 源侧及时性"排：valuation（全市场估值，最常用）→ lhb/block/margin
        # → holder/lockup/dividend（窗口族，低频）。
        "cmds": [
            ["{PY}", r"scripts\v2\落地\东财落地.py", "--dataset", ds, "--date", "{END}"]
            for ds in ("valuation", "lhb", "block", "margin", "holder", "lockup", "dividend")
        ],
        "note": "七数据集逐条（脚本无 all）；两融等源侧常在次日才发布，缺一天属正常",
    },
    "gpcw": {
        "cmd": ["{PY}", r"scripts\v2\落地\财务免费源日更.py"],
        "note": "按源声明 hash 判定，仅重下变化的期文件（含老期被更正的重打包）",
    },
    "pool": {
        "cmd": ["{PY}", r"scripts\v2\落地\中证调样公告落地.py"],
        "note": "调样公告原件（含 2010~2019 附件官网已丢的缺口，不可再生）",
    },
    "fut": {
        # ⚠️ 必须带**显式区间**：脚本缺省只补"最近 3 个交易日"，更早的缺口（`--full` 首次
        #    回补落下的深窗口）不会自动回头；显式区间会把窗口内所有交易日按账本重取。
        "cmd": ["{PY}", r"scripts\v2\落地\期货日更.py",
                "--since", "{START}", "--until", "{END}"],
        "note": "按显式区间重取分钟/日线（幂等：区间内已有的按账本覆盖写）",
    },
    "index": {
        # **请求日制**（2026-10-18 接入）：源只提供"最近 count 根的窗口"，**没有**"历史某天的
        #   窗口快照" ⇒ 补拉只能是"重跑一次、把最新窗口落一份"，回填历史在物理上不可能。
        #   因此 `lookback_days=1`：每晚跑一次即可，不做按日回填（这与 crypto/ann 的语义不同）。
        "cmd": ["{PY}", r"scripts\v2\落地\指数日线腾讯.py"],
        "note": "重跑日更拉最新窗口并落原始层（19 只 ≈ 25s；历史窗口不可再生）",
    },
    "etf": {
        # 同 `index`：**窗口制源**，重跑日更即"把最新窗口重新落一份"。
        # ⚠️ 补拉**不能**回填历史某天（源不给历史窗口快照）⇒ 与 index 一样是"重跑"语义，
        #    不是"按日回填"。缺口由 `原始层质检.py::etf_check()` 判出（对照事实层逐日）。
        "cmd": ["{PY}", r"scripts\v2\落地\ETF日更.py"],
        "note": "重跑日更拉最新窗口并落原始层（bfq+qfq；历史窗口不可再生）",
    },
}

#: 永久不补的存量（老板 2026-10-13 明确）：公告域的历史一律不回补
NEVER_BACKFILL: dict[str, str] = {
    "ann": "老板 2026-10-13 明确：公告存量历史成本过高，不补；只从上线日起覆盖",
}
