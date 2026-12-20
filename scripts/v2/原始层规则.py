# -*- coding: utf-8 -*-
r"""原始层覆盖规则（配置正本）—— "某个 lake 表的日子，原始层该有什么文件"。

为什么要有这个文件
==================
判据（`质检\原始层质检.py`）与补拉任务（`scripts\v2\补拉原始层.py`）都要回答同一个问题：
**"lake 里有数据的那一天，原始层该有哪些文件？"** —— 这个映射是**域特有的知识**，
写死在代码里会让"加一个域"变成"改两个脚本"。所以单独成配置。

字段
====
    key         lake 注册表的键（biz/fin/idx/pools/ind/crypto/ann/rep/fut），"" 表示不查 lake
    table       要对照的表（视图也行）
    date_col    该表的"日"列（用于按日列出 lake 有数据的日子）
    lake_since  只从这个日期起要求原始层有文件（**存量不补** ⇒ 早于它的不算缺口）
                · `None` = 从该表最早日开始要求（慎用：会把历史存量全算缺口）
                · 字符串 YYYY-MM-DD = 硬起点
                · "@INIT" = 用「已接受缺口」账本里的 `init_date`（推荐）
    ident_lag   原始层文件的 ident 模板（按 lake 的一行推导）；`None` = 只判"该日有文件"
    id_cols     逐标识细判时**从 lake 取哪几列**（缺省 `[id_col]`）；模板里出现的占位符
                必须都能由它供应（如 `crypto.kline` 要 `symbol`+`freq` 两列）
    id_where    可选：**只在这个 lake 行的子集上**要求原始层字节（SQL 谓词，如
                `source <> 'binance'`）。用途 = 同一张表里不同**落地通道**的字节需求不同时，
                把期望集合锚在"字节只能从这条通道的重建路径取"的那部分行上。
                ⚠️ 谓词由本文件作者书写（不走命令行输入）；**不许带表别名**（判据的 SQL
                只有裸列名，没有 alias）。⚠️ 它同时作用于粗判（日）与细判（标识），
                但**不作用于 RW-3 新鲜度**（那是域级"最新一天"口径，与行子集无关）。
                🔴 加它的正确姿势是"先量准不加会假红多少"，见 `crypto.mark_price` 的立条依据。
    derived_evidence  可选：某些标识的**源字节不是"逐标的响应"**时，指定替代证据源。
                当前唯一取值 `"metrics"`：当某个 (日 × 标识) 在 lake 里**只有
                `period='5m'` 的行**（那些行由 `metrics_5m` 派生，源侧从未有过对应的
                REST 响应），证据改为「当日原始层有 `<SYM>.metrics`」。
                🔴 四条硬约束（少一条就变成静默降级）：
                  ① **逐标识**判定：同一 (日×标的) 只要还有非 5m 行，那些标识仍按原口径；
                  ② sidecar 必须自证（`derived_from=='metrics_5m'` ∧ `period=='5m'` ∧
                     `covered_symbols` 是正整数 ∧ 当日 metrics 档数 ≥ covered_symbols），
                     否则判红（fail-closed）；
                  ③ 缺 metrics 档的标的**照样判红并点名** `<SYM>.metrics`；
                  ④ 只有显式登记了本字段的规则才走这条路（禁止全局开关 —— 其它数据集
                     一个字节的判定都不许被顺带放宽）。
    spec        说明（给人读，会在 FAIL 明细里带出来）
    known       已知/已接受的缺口（登记在 `_state\原始层\已接受缺口.json`，补拉修好后要清）

    ── 窗口制源的**覆盖区间**语义（2026-10-18 老板拍板方案 (d)，见 `_wp_E.md` §3）──
    cover_semantics  True = 「该数据日存在一份**覆盖它**的响应」即算齐（不再要求文件必须在
                 **当日目录**里）。只对**源不能按日请求**的域开（fut/index/etf），
                 以及"区间请求起点归档"的域（crypto 全家：一份响应覆盖多日、归档在起点日）。
    cover_back_days 覆盖它的响应可能落在**更早**几天的目录里（crypto/区间起点归档语义）
    cover_fwd_days  覆盖它的响应可能落在**更晚**几天的目录里（fut/index/etf：归档在窗口末日）
    cover_probe     从**字节**解析覆盖区间的方式（`""` = 只信 `.meta.cover`）：
                · `"binance_json"` Binance klines/funding/stats 的原样 JSON
                · `"fut_jsonp"`     新浪 jsonp（`var _t=([...]);`，多周期合并成一份）
                · `"vision_zip_csv"` data.binance.vision 归档（gzip 包 ZIP、ZIP 内是 CSV，
                    按 `open_time`/`calc_time` 等时间列取日集合；与 `binance_json` 的区别
                    只在**不认 JSON**，用于"载荷确定是归档 ZIP"的源，取证强度同样 = 字节）
                · `"tencent_day"`   腾讯 fqkline day（`data.<code>.day=[[日,…],…]`）
                ⚠️ **字节 > 元数据**：prober 能解析时以解析结果为准，`.meta.cover` 只作兜底；
                   两者都有且**冲突**时单独计数（`cover_meta_conflict`）——不许静默采信元数据。
    cover_meta_fallback  解析不出字节时，是否允许用 `.meta`/请求参数推的区间兜底（缺省 True）。
                🔴 腾讯系（`idx.day`/`etf.day`）与 `fut.kline` **必须 False**：它们的
                "请求窗口" ≠ "响应实际覆盖窗口"（腾讯 `count` 封顶只回最近 250~260 根；
                fut 的 params 里根本没有日期）⇒ 兜底 = 假绿。`crypto.*` 保持 True：
                它的 params 就是本次请求的 `startTime/endTime`，与载荷同一批。

⚠️ **不许为了让判据变绿而放宽这里** —— 放宽 = 静默降级，是本仓铁律禁的。
   真有不补的存量，登记进「已接受缺口」账本并写理由。
"""
from __future__ import annotations

import csv
from bisect import bisect_right
from datetime import datetime, timedelta
from pathlib import Path

try:  # 路径单一来源 = `scripts\v2\路径.py`（下面只用 ROOT，不另写死盘符）
    from 路径 import ROOT as _ROOT
except Exception:  # pragma: no cover - 裸导入/容器兜底（与 `路径.py` 同规则）
    import os

    # 兜底也**不写死盘符**：与 `路径.py::_resolve_root()` 完全同规则 ——
    # `ADATA_ROOT` 优先，缺省 = 本文件上两级（`scripts\v2\原始层规则.py` → 仓根），
    # 从快照恢复到别处 / 容器裸导入时跟着走。⚠️ 必须是上一级 `parents[2]`（不是 `parents[1]`：
    # 那是 `scripts\`，会错一级）；且必须返回 `Path`（下面 `CALENDAR_CSV = _ROOT / "元数据" / …`
    # 是做路径拼接，原先的 str 兜底一旦真被触发就 TypeError —— 2026-11-17 一并修正）。
    _ROOT = Path(os.environ.get("ADATA_ROOT") or Path(__file__).resolve().parents[2])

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
    # ⚠️ 与 fut 同语义：腾讯 mkline m1 每次固定回 **800 根 ≈ 3.3 个交易日**，
    #    但**落地是"响应里取到 bar 的每个交易日各落一份"**（同一份字节复制 N 份，
    #    `分钟腾讯日更.py::_raw_land`）⇒ 每个被覆盖交易日的**当日目录里就有字节** ⇒
    #    逐 (交易日 × ts_code) 的**严格**判据成立，**故本条不开 `cover_semantics`**。
    #    🔴 为什么明确不开（2026-10-18 老板拍板 (d) 时点名的四域里有它）：把已经"逐日有字节"
    #    的域改成"覆盖即可"是**放宽**（能让"某天没跑"从红变绿）—— 判据只能变严或保持。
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
    # ⚠️ 与其它域**语义不同**：新浪分钟端点每次返回最近 1023 根（1m≈4 交易日、
    #    60m≈9 个月），**一个响应同时覆盖很多交易日**，且根数不随请求参数变
    #    （端点只收 `symbol`(+`type`)，**没有任何日期/条数参数** ⇒ "只取某一天"物理上做不到）。
    #    落地的自然键因此是「**请求日/窗口末日** × 合约」（`期货日更.py:516 daykey=keep_days[-1]`），
    #    而 lake 的日列是 `trading_day` ⇒ 一份响应罩的交易日里，**只有末日那个目录里有文件**。
    #
    # 🔴 判据口径（2026-10-18 老板拍板 (d)）：**「每个 (交易日 × 合约) 都要有一份覆盖它的响应」**
    #    —— 不再要求文件必须在**当日目录**里，但**必须能从字节里证明确实覆盖那一天**
    #    （`cover_probe="fut_jsonp"`：直接解 jsonp 里每根 bar 的日期；解不出就不认）。
    #    这条把"字节就在邻日目录"从**假红**变成**有据的绿**，同时**不是**放宽：
    #    若某 (交易日×合约) 的字节**在整段邻日窗口里都找不到覆盖它的响应**，仍然判红。
    #    历史包袱：本条注释曾写"自然键是请求日×合约"，而 `ident_lag` 却写 `{symbol}`
    #    （= 要求每个交易日都有文件）——**注释与判据自相矛盾**（包 E 取证）。现已统一。
    {
        "name": "fut.kline",
        "domain": "fut",
        "key": "fut",
        "table": "fut_kline",
        "date_col": "trading_day",      # 夜盘归下一交易日后的交易日列
        "lake_since": "@INIT",
        "id_col": "symbol",
        "ident_lag": "{symbol}",
        # 覆盖语义：字节可能落在**更晚**的目录（归档在窗口末日）也可能落在**更早**的目录
        # （夜盘归属：周五夜盘 21:0x~23:0x 的 bar 属于下周一 trading_day，响应归档在周五目录；
        #   `cover_back_days` 缺省=0 的语义是「无下界」= 所有更早目录都在窗口里，故**不用**设
        #   back 上限 —— 设 3 反而会把长假后夜盘的上一开市日目录挡在窗外。2026-12-20 实测）。
        #   2026-12-20（DEF-20261207-02，老板批）修的是 `covers_day(fut_like=True)` 的日历日映射：
        #   从「day-1（日历日）」改成「上一**开市日**」。
        # 30 天向后足够覆盖"1m 窗口 ≈4 交易日 + 落地滞后几轮"（实测 12 处最远隔 3 天）。
        "cover_semantics": True,
        "cover_probe": "fut_jsonp",
        "cover_fwd_days": 30,
        # fut 的 `.meta.params` 里**没有任何日期**（只有 `freqs`）⇒ 本来就推不出覆盖区间；
        # 显式关掉"元数据兜底"，口径写成"**只认字节**"，与 index/etf 同一档严格度。
        "cover_meta_fallback": False,
        "spec": "每个有 K 线的 (交易日 × 合约) 都要有一份**覆盖它**的响应"
                "（窗口制源：一份响应罩多日，字节可能落在邻日目录，须能从字节证明）",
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
    # ── 期货：两张**派生表** + 一张**快照表**（2026-11-11 登记，DEF-20261110-63）──────
    #
    # 🔴 为什么登记（同「加域不加规则 = 该域永远没人管」那族）：`fut_main`（主力合约映射）与
    #    `fut_oi_daily`（逐日逐合约持仓量）是**从原始层派生**的表 —— 它们本身没有独立取数，
    #    但"派生表的每一天都必须有当天的原始层输入"是可判的：`期货日更.py` 每次跑都会落
    #    `contracts_<market>`（快照）+ 每合约 jsonp（K 线，+ `margin_jifco` 日频）。
    #    ⇒ 判据 = **日级**（`ident_lag=None`：原始层的 ident 是 `contracts_*`/合约代码，
    #    与 `fut_main` 的行推不出精确对应），证"那天日更真跑过"。
    #    ⚠️ 强度说实话：日级只证"那天有输入"，不证"派生得对"。派生正确性由
    #    `期货质检.py`（F1~F9）与 `加密重建对拍`/业务层重建负责，本表不重复造。
    #
    # 🔴 2026-11-14 加 `night_session_label=True`（b2 的 RW-1 连两日红）：
    #    这两张表的 `trading_day` 是**夜盘归属后的标签**，`期货日更.py` 在 T 日 03:5x 跑完
    #    会先把 **T+1** 的映射/OI 预置写进去（实测 2026-11-14 03:58~03:59 落
    #    `trading_day=2026-11-16` 的 fut_main 83 行 / fut_oi_daily 856 行，而 11-16 是
    #    下一个交易日、当晚还没有自己的运行日目录）。旧判据按"有行 ⇒ 那天该有原始层目录"
    #    判 ⇒ **每天必然红最后一天**（lake_days 25 / raw_days 24 / missing 1）。
    #    ⇒ 判据侧把这一种「前视标签」摘成"待判日"（不进缺口、不登记豁免账本）：
    #      d > max(已有原始层日) 且 d 恰好是 max 之后**第一个**开市日 且 其前一开市日已有目录。
    #      真实缺日（中间某天没落）**照旧判红** —— 摘的只是"未来标签"这一种。
    {
        "name": "fut.main",
        "domain": "fut",
        "key": "fut",
        "table": "fut_main",
        "date_col": "trading_day",
        "lake_since": "@INIT",
        "id_col": None,
        "ident_lag": None,              # 日级：只判"该交易日有原始层输入"
        "night_session_label": True,    # trading_day 是夜盘归属标签 ⇒ 未来标签日不算缺
        "spec": "每个有主力合约映射的交易日，原始层该有当天的 contracts_*/合约 jsonp"
                "（派生表；日级判据只证当天日更真跑过）",
    },
    {
        "name": "fut.oi_daily",
        "domain": "fut",
        "key": "fut",
        "table": "fut_oi_daily",
        "date_col": "trading_day",
        "lake_since": "@INIT",
        "id_col": None,
        "ident_lag": None,              # 日级（同上）
        "night_session_label": True,    # 同上（OI 与主力映射同一轮预置）
        "spec": "每个有持仓量的交易日，原始层该有当天输入（F6「同日」证据表；日级判据）",
    },
    # 品种清单（2026-11-11 登记）：**全量快照**（82 行、`updated_at` 只有一个值簇）⇒
    # 拿"快照的写入时刻"去逐日比对无意义（与 `crypto.symbol_meta`/`pool.rules` 同族）。
    {
        "name": "fut.variety",
        "domain": "fut",
        "key": "",
        "table": "fut_variety",
        "date_col": "",
        "lake_since": "@INIT",
        "ident_lag": None,
        "period_keyed": True,           # 语义="本表不逐日比 lake"
        "note": "品种清单是全量快照（覆盖写）⇒ 只做存在性判据，不做逐日对照",
        "spec": "品种清单的源响应体（由 contracts 快照派生，落盘于同一批原始层文件里）",
    },
    # ── 加密：源窗口最紧（OI/多空/主动买卖 30 天），P0 ──────────────────────
    #
    # 🔴 **E-04（2026-10-18 老板批，红线①明确授权）**：`crypto.kline` 的 ident 曾是
    #    `{symbol}.klines`（**不含周期**），而取数侧 `binance_klines` 的缺省键也是它
    #    ⇒ 同一标的日更要跑 8 档（1m/5m/15m/30m/1h/4h/8h/1d），**8 份响应依次写同一个文件**，
    #    每 (标的×日) 只剩**最后一次写入那一档**的字节，**7/8 字节丢失**（实测 10-14 的 178 份
    #    全是 `interval=1m`、10-16 的 525 份是 `{15m:67,1m:382,1d:76}`，只有读 `.meta` 才看得出）。
    #    ⇒ 现在 ident 与 `raw_key` **逐字对齐**为 `{symbol}.klines.{freq}`，判据也**逐档**对账
    #    （`id_cols=[symbol, freq]`：lake 里有的每一档都要有覆盖它的响应）。
    #    ⚠️ 老板批的写法是 `{symbol}.klines.*`（前缀匹配）。这里实现成**精确的 `{freq}`**：
    #       前缀匹配会把**事故留下的坏文件** `SYMBOL.klines.gz` 也算成命中（`"SYMBOL.klines.gz"`
    #       `.startswith("SYMBOL.klines.")` == True）⇒ **假绿**。精确形态是**严格更强**的判据
    #       （变严不需要批；放宽才需要）。见 `工作区\数据层修复_20261018\_wp_F.md`。
    {
        "name": "crypto.kline",
        "domain": "crypto",
        "key": "crypto",
        "table": "kline",
        "date_col": "trade_date",       # 不存在时回落到 CAST(ts AS DATE)
        "lake_since": "@INIT",
        "id_col": "symbol",
        "id_cols": ["symbol", "freq"],  # 逐 (标的 × 周期) 对账（E-04）
        "ident_lag": "{symbol}.klines.{freq}",
        # 🔴 **另一种归档形态也算证据**（2026-10-20 加）：静态站通道（`加密日更.py --source vision`）
        # 落的是**同一个数据事实**的 CSV 载荷（`data.binance.vision` 的月度/日度 ZIP 里的 CSV，
        # 原样字节 gzip 存成 `<SYM>.klines.<IV>.csv.gz`）。它不叫 `.klines.<IV>` 是因为**格式不同**：
        # API 那份是 JSON（`--from-raw` 要按 JSON 回放），CSV 必须分开命名才不会互相污染。
        # 不加这一行会怎样（实测）：生产侧 2026-10-20 用静态站把 1.58 亿行灌进库之后，
        # 本判据把 **60 个 (日×标识)** 报成"缺原始层"（2026-10-17/18 的 5m，例 0GUSDT/ASTERUSDT/
        # 币安人生USDT）—— 文件就在**当日目录**里，只是名字带 `.csv`。这不是"放宽"：
        # 判据本意是"lake 有数据的日子，原始层必须有源字节"；**字节在不在**才是判据，格式不是。
        # ⚠️ 取证强度要说准（别写成"更严"）：JSON 那份走**字节解析**（evidence=bytes），
        #    CSV 只能走 `.meta.cover`（evidence=meta）—— **比字节软**。但它仍要求两件事：
        #    ① 当日目录里**真有** `.csv.gz`；② `.meta.cover` 覆盖到这一天。
        #    命中条数进 `原始层质检` 的 `detail_alt_hits`（可数可审），不是"把缺判成有"。
        "ident_alts": ["{symbol}.klines.{freq}.csv",
                       # 🔴 **日度归档另一种命名**（2026-10-25 补，`DEF-20261024-03` 清理时抓到）：
                       #    `_visionsrc.ident_of(daily=True)` 落的是 `<SYM>.klines.<IV>.d.csv`
                       #    （给日度档单独一个 ident，避免"月首那天月度档与日度档抢同一个文件名"）。
                       #    不加这一行会怎样（本仓实测）：vision 把 10-23 的 6 只标的
                       #    （1000000BOBUSDT / EPICUSDT / MITOUSDT / PROMPTUSDT / PTBUSDT /
                       #    PUMPBTCUSDT —— 都是 **API 取不到、只有静态站有** 的那批）灌进库之后，
                       #    门禁「原始层质检」RW-1 报"对应日目录里没有原始层文件"——**字节就在那儿**，
                       #    只是名字是 `.d.csv`。这是**假红**，不是放宽：判据本意是"lake 有数据的日子，
                       #    原始层必须有源字节"，字节在不在才是判据，**格式/命名不是**。
                       #    ⚠️ 取证强度同 `.csv`：只能走 `.meta.cover`（evidence=meta，比 JSON 那份的
                       #    字节解析软），且仍要求"当日目录真有文件 + cover 覆盖该日"。
                       "{symbol}.klines.{freq}.d.csv"],
        # 覆盖语义：区间请求的载荷归档在**请求起点日** ⇒ 覆盖 D 的响应可能在**更早**的目录里
        # （实测：一次 10-13~10-18 的回补请求把 525 份文件全落进 `2026-10-13/`）。
        "cover_semantics": True,
        "cover_probe": "binance_json",
        "cover_back_days": 60,
        "spec": "每个有 K 线的 (UTC 日 × 标的 × **周期**) 都要有一份覆盖它的响应"
                "（逐档；区间响应的字节可在更早的目录里，须能从字节证明）",
    },
    {
        "name": "crypto.funding",
        "domain": "crypto",
        "key": "crypto",
        "table": "funding",
        "date_col": "",                 # 用 CAST(funding_time AS DATE)
        "lake_since": "@INIT",
        "ident_lag": "{symbol}.funding",
        # 🔴 **退市标的只有静态站月档**（2026-11-11 加，f3 假红的根因）：`crypto.funding` 的
        #    API 通道只对**在飞**标的给数据；退市/归档标的（2026-11-11 实测 EOSUSDT /
        #    FRONTUSDT / MATICUSDT，`symbol_meta.status = DELISTED_ARCHIVED`）只能从
        #    `data.binance.vision` 的**月度 ZIP** 取 —— `加密归档源.py:97` 落的是
        #    `<SYM>.fundingRate.gz`、归到**该月 1 日**目录（period='1M'），载荷是 gzip 包 ZIP。
        #    不加这一行会怎样（现场）：57 个 (交易日 × 标识) 被判"对应日目录里没有原始层文件"
        #    （2026-10-13~10-29 那 3 只连续每天各一条），而 `2026-10-01\<SYM>.fundingRate.gz`
        #    里就躺着覆盖整个 10 月的源字节 —— **假红**，不是缺口。
        #    ⚠️ 取证强度说准：这份走**字节解析**（`probe_vision_zip_csv` 解 ZIP→CSV 的时间列，
        #    evidence=bytes），比 kline 那两条 `.csv` 的 meta 取证更硬；且仍要求
        #    ① 期日目录里**真有**文件；② ZIP 的 CSV 里**真有**那一 UTC 日的行。
        #    第三方通道（REST/API 的 `.funding` JSON）优先级不变：主 ident 仍排在最前。
        "ident_alts": ["{symbol}.fundingRate"],
        # 同上：包 E 的 6 天回补把 525 份文件落在 `2026-10-13/`，判据须认它能覆盖 10-14~10-18
        # （否则 2625 处"缺"里绝大多数是**把已有字节判成没有** —— 那是判据口径问题，不是缺口）。
        "cover_semantics": True,
        "cover_probe": "binance_json",
        "cover_back_days": 60,
        "spec": "每个有资金费的 (UTC 日 × 标的) 都要有一份覆盖它的响应"
                "（区间响应的字节可在更早的目录里，须能从字节证明；退市标的的月档 ZIP 算）",
    },
    # ── 标记价归档（markPriceKlines，2026-11-18 登记，DEF-20261112-16）──────────────
    #
    # 🔴 这条规则守的是「**只能由归档重建的**标记价」，**不是**"每个 funding 行都要有标记价归档"。
    #    为什么不能一概要求（2026-11-18 只读实测，读数就是本条的立条依据）：
    #      · REST 通道的 `funding` JSON **自带 `markPrice`** ⇒ 标记价字节就在 `<SYM>.funding`
    #        里，已由 `crypto.funding` 守着；再要求 `<SYM>.markPriceKlines.1h` = 要求同一事实
    #        落两份字节 ⇒ **假红**：@INIT 窗口（2026-10-13~11-17）18,883 个 (日×标的) 里会有
    #        **16,432 个**被判缺（命中率仅 12.98%）—— 因为归档**只对待补的行才落**。
    #      · 真正离不开归档的 = **非 REST 通道**的行：当前只有静态站 `binance-vision`
    #        （`fundingRate` 月档 ZIP 里没有 markPrice 列，`落地\加密归档源.fill_mark_price_rows`
    #        必须拿 markPriceKlines 把标记价补齐）⇒ `id_where` 把期望集合锚在这批行上。
    #      · 该批在 @INIT 窗口实测 = **57 个 (日×标的)**：EOSUSDT / FRONTUSDT / MATICUSDT
    #        三只 `DELISTED_ARCHIVED` × 19 天（2026-10-13~10-31），字节在
    #        `crypto\2026-10-01\<SYM>.markPriceKlines.1h.gz`（2026-10-01 目录里 130 份月档，
    #        含这 3 只；实测每份解出 31 个日）⇒ 期日目录 + 字节取证认得，缺口 0。
    # ⚠️ **未覆盖的一类**（口径上分不出来，别当成已覆盖）：REST 行**当初** markPrice 为空、
    #    事后由归档补上的 —— 补完后它与 REST 自带值的行长得一样（`funding` 没有 provenance 列）。
    #    实测 @INIT 以来这类 **0 行**；存量 1,014 行全在 2023 年之前（早于 @INIT，不在判据窗口）。
    # ⚠️ **新增数据通道时必须回来复核本条**：若某新通道的载荷**自带** markPrice，
    #    `source <> 'binance'` 就会给它判假红 ⇒ 那时要么把它加进白名单、要么改口径。
    # ⚠️ hourly 齐不齐**不在本条**（本条只判"该日×标的有没有覆盖它的标记价字节"）：
    #    逐小时完备性由 `加密质检.py` 的 C10（标记价可用率 + 三分支归因）与 C16 判。
    {
        "name": "crypto.mark_price",
        "domain": "crypto",
        "key": "crypto",
        "table": "funding",             # 标记价是 funding 的列（lake 里没有独立表）
        "date_col": "",                 # 用 CAST(funding_time AS DATE)
        "lake_since": "@INIT",
        "id_col": "symbol",
        "id_where": "source <> 'binance'",
        "ident_lag": "{symbol}.markPriceKlines.1h",
        # daily 档（`<YYYY-MM-DD>\<SYM>.markPriceKlines.1h.daily.gz`）= 同一事实的另一种
        # 归档形态 ⇒ 算齐。⚠️ 实测现有 799 份 daily **全部早于 @INIT**（2025-10~2026-06），
        # 窗口内不存在 daily 形态 ⇒ 这一行是给将来 daily 兜底留的口径，不是当前读数来源。
        "ident_alts": ["{symbol}.markPriceKlines.1h.daily"],
        # 🔴 2026-12-02（DEF-20261202-04，Cleaner B 实测）：**期望集合必须按字节收窄**。
        #    `source <> 'binance'` 只是"落库来源标签"，不等于"标记价只能来自归档"——
        #    实测该谓词在 @INIT~2026-12-02 的 51 个日目录里圈出 **6,451** 个 (日×标的)，
        #    逐份解 `.funding.gz` 后只有 **178** 个真的没有 REST markPrice（其余 6,273 个
        #    的标记价就在 REST `.funding` 载荷里，判它们缺 = 假红；12-02 03:30 那轮报的
        #    3,132 个绝大多数出自这里）。⇒ 期望集合 = `source <> 'binance'`
        #    **∩「该日 `<SYM>.funding*.gz` 载荷里没有非空 markPrice」**；
        #    复核入口 = `原始层质检.py::rest_funding_has_mark_price()`（解压后判，不看文件名）。
        #    ⚠️ 这不是放宽：REST 自带 markPrice 的行，其字节由 `crypto.funding` 那条规则守；
        #       而**真离不开归档**的行（退市归档标的没有 REST 分片）仍在集合里 ——
        #       实测收窄后的 178 个**全部属于 5 只 DELISTED_ARCHIVED**（DEF-20261202-05 的
        #       30 对 11-25~30 也在其中，两张单不会互相洗白）。
        "exempt_if_rest_mark_price": True,
        "cover_semantics": True,
        # 月档 = gzip 包 ZIP、ZIP 内是 klines CSV（表头 `open_time`，毫秒）⇒ 按时间列取日集合
        "cover_probe": "vision_zip_csv",
        "cover_back_days": 60,
        "spec": "非 REST 通道（静态站归档）的每个 (UTC 日 × 标的) 都要有一份覆盖它的"
                "标记价响应（markPriceKlines 月/日档，字节须能证明覆盖该日）；"
                "REST 行的标记价随 `.funding` JSON 落地，由 `crypto.funding` 守",
    },
    # ── 加密统计族三兄弟（2026-11-11 登记，DEF-20261110-63）──────────────────
    #
    # 🔴 为什么现在登记：本源类**从 2026-10 起就在写原始层**（`加密日更.py` 逐标的落
    #    `<SYM>.open_interest.gz` / `<SYM>.long_short.<kind>.gz` / `<SYM>.taker_ratio.gz`），
    #    但规则表里只有 `crypto.kline` 与 `crypto.funding` ⇒ RW-1 **结构上永远判不到它们**
    #    （加域不加规则 = 该域永远没人管，与 `xdxr.events` 同型的假绿）。
    #    实测（2026-11-11 只读盘点）：原始层三族各 41 天有文件（各 522/1566/522 份/天），
    #    lake 侧各 69 天 —— 差额全是 2026-10-13 上线日之前的存量（源侧 30 天墙已过，
    #    物理不可再生）⇒ 用 `@INIT`（= 2026-10-13）卡住，与 `crypto.kline` 同一口径。
    # ⚠️ 覆盖语义同 crypto 全家：区间请求的字节归档在**请求起点日**，覆盖 D 的响应可能在
    #    更早的目录里（`cover_back_days=60` 与 kline/funding 一致）。
    # ⚠️ 统计族源侧**只保留最近 30 天** ⇒ 漏一天就永久不可再生，比 kline 更急（判据价值最高）。
    {
        "name": "crypto.open_interest",
        "domain": "crypto",
        "key": "crypto",
        "table": "open_interest",
        "date_col": "ts",
        "lake_since": "@INIT",
        "id_col": "symbol",
        "ident_lag": "{symbol}.open_interest",
        # 派生证据源（A 方案，2026-11-19 老板批；实测依据见本族上方注释的「派生单元」段）：
        # `open_interest` 在 2026-09 之后同时有 1h（REST，落 `<SYM>.open_interest`）与
        # 5m（从 `metrics_5m` 派生，源侧无逐标的响应）两种行 ⇒ **只有 5m 行**的标识认
        # 当日 `<SYM>.metrics`；还有 1h 行的标识仍按原口径要 `<SYM>.open_interest`。
        # 实测（只读）：2026-10-13~11-18 的 316 条"缺"**全部**是只有 5m 行的标的，
        # 且当日 `<SYM>.metrics` **316/316 全在**。
        "derived_evidence": "metrics",
        "cover_semantics": True,
        "cover_probe": "binance_json",
        "cover_back_days": 60,
        "spec": "每个有持仓量的 (UTC 日 × 标的) 都要有一份覆盖它的响应"
                "（源侧只留 30 天；逐标的 ident 见 `_cryptosrc.py`）",
    },
    {
        # `kind` ∈ {global_account, top_account, top_position}（2026-11-11 实测库内取值）：
        # 同一 (标的×日) 有**三份**响应，故必须 `id_cols` 两列细判 —— 只按 symbol 判会
        # 让"某一口径整族没落"看不见（3 份里缺 2 份仍是"该 symbol 有文件"）。
        "name": "crypto.long_short",
        "domain": "crypto",
        "key": "crypto",
        "table": "long_short",
        "date_col": "ts",
        "lake_since": "@INIT",
        "id_col": "symbol",
        "id_cols": ["symbol", "kind"],
        "ident_lag": "{symbol}.long_short.{kind}",
        # 派生证据源（A 方案，2026-11-19 老板批）。这一族最典型：
        # `top_trader_account` / `top_trader_position` 两个口径**只有 5m 派生行**
        # （原始层从来没有 `<SYM>.long_short.top_trader_*` 这种文件，落地脚本也不产），
        # 而 `global_account` / `top_account` / `top_position` 有 1h 的 REST 响应。
        # ⇒ 逐**标识**判：只有 5m 行的那个 kind 认当日 `<SYM>.metrics`；
        #    有 1h 行的 kind 仍按原口径要 `<SYM>.long_short.<kind>`。
        # 实测（只读）：37,753 条"缺"里 37,628 条是这类"标的另有 1h、但这个 kind 只有 5m"，
        # 125 条是整只标的只有 5m；**37,753/37,753 当日都有 `<SYM>.metrics`**。
        "derived_evidence": "metrics",
        "cover_semantics": True,
        "cover_probe": "binance_json",
        "cover_back_days": 60,
        "spec": "每个有多空比的 (UTC 日 × 标的 × 口径 kind) 都要有一份覆盖它的响应",
    },
    {
        "name": "crypto.taker_ratio",
        "domain": "crypto",
        "key": "crypto",
        "table": "taker_ratio",
        "date_col": "ts",
        "lake_since": "@INIT",
        "id_col": "symbol",
        "ident_lag": "{symbol}.taker_ratio",
        # 派生证据源（A 方案，2026-11-19 老板批）：口径同 `crypto.open_interest`。
        # 实测（只读）：2026-10-13~11-18 的 4 条"缺"全是只有 5m 行的标的，
        # 且当日 `<SYM>.metrics` **4/4 全在**。
        "derived_evidence": "metrics",
        "cover_semantics": True,
        "cover_probe": "binance_json",
        "cover_back_days": 60,
        "spec": "每个有主动买卖比的 (UTC 日 × 标的) 都要有一份覆盖它的响应",
    },
    # ── 合约元数据（2026-11-11 登记，DEF-20261110-63）：**全量快照**，非日频 ─────────
    #
    # 原始层 ident = `exchange_info`（`_cryptosrc.py::symbol_meta` 一次拉全市场），
    # 目录日 = 请求日；lake `symbol_meta` 是**覆盖写**的当前快照（689 行、updated_at 只有一个
    # 值簇）⇒ 拿"lake 的日"逐日对照会一片假红。`period_keyed=True` = 只判"该域落过东西"。
    # ⚠️ 强度说实话：这条**弱**（只证明"有快照"，不证明"今天的快照新鲜"）。新鲜度另有
    #    `加密质检.py::C19`（三表新鲜度）在判 —— 本规则不重复造第二套口径。
    {
        "name": "crypto.symbol_meta",
        "domain": "crypto",
        "key": "",
        "table": "symbol_meta",
        "date_col": "",
        "lake_since": "@INIT",
        "ident_lag": "exchange_info",
        "period_keyed": True,
        "note": "全量快照（非日频）⇒ 逐日对照无意义；新鲜度由 加密质检 C19 判",
        "spec": "合约元数据快照的源响应体（exchange_info，一次全市场）",
    },
    # ── TradFi 永续（2026-12-05 新增，DEF-20261205-01 阶段 A）：独立域，**不塞 crypto** ──
    #
    # ⚠️ 历史区间（最早 2025-12-11 ~ 2026-12-04）由**一次全历史回补**的响应覆盖：
    #    字节归档在**各标的 onboard 日的目录**里，是"一次回补"而不是"每天一份" ⇒
    #    `lake_since` 从阶段 A 上线日起算，**存量历史不按日要求**（不许把一次回补
    #    硬拗成逐日文件）。上线日之后日更按「最近窗口」归档（请求起点日），
    #    `cover_back_days` 认邻日 —— 两条路的字节都在原始层，判据按"覆盖"认领。
    {
        "name": "tradfi.kline",
        "domain": "tradfi",
        "key": "tradfi",
        "table": "tradfi_kline_1d",
        "date_col": "date",
        "lake_since": "2026-12-05",
        "id_col": "symbol",
        "ident_lag": "{symbol}.klines.1d",
        "cover_semantics": True,
        "cover_probe": "binance_json",
        "cover_back_days": 60,
        "spec": "每个有日线的 (UTC 日 × 标的) 都要有一份覆盖它的 kline 响应字节"
                "（上线日前历史由 2026-12-05 全历史回补一次性覆盖，不逐日要求）",
    },
    {
        "name": "tradfi.symbol_meta",
        "domain": "tradfi",
        "key": "",
        "table": "tradfi_symbol_meta",
        "date_col": "",
        "lake_since": "2026-12-05",
        "ident_lag": "exchangeInfo",
        "period_keyed": True,
        "note": "全量快照（非日频）⇒ 逐日对照无意义；新鲜度由 TradFi质检 T1 判（要求当日快照）",
        "spec": "TradFi 元数据快照的源响应体（exchangeInfo，一次全市场）",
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
        # 覆盖语义（2026-10-18 老板拍板 (d)）：源只提供"最近 count 根的窗口"，**没有**
        #   "历史某天的窗口快照" ⇒ 落地按「响应里最新的交易日」归档，一份响应覆盖它之前的窗口。
        #   判据 = 每个有指数的交易日都要有**覆盖它**的响应；覆盖它的那一次运行可能发生在
        #   稍晚的日期（那天没跑成、补跑时窗口仍罩得住 D）⇒ `cover_fwd_days` 给 45。
        "cover_semantics": True,
        "cover_probe": "tencent_day",
        "cover_fwd_days": 45,
        # 🔴 **只认字节**：腾讯 `param=<key>,day,<start>,<end>,<count>,bfq` 里的窗口是**请求**窗口，
        #    而源按 `count` 封顶（实测只回最近 250~260 根）⇒ 拿 params 推覆盖会**大于**真实覆盖
        #    ⇒ 那是一条假绿路径。index/etf 一律不做元数据兜底。
        "cover_meta_fallback": False,
        "spec": "每个有指数日线的交易日的每只 ts_code，都要有一份**覆盖它**的窗口响应"
                "（自然键 ts_code.day.<窗口>；须能从字节证明覆盖）",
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
        # 覆盖语义（同 `idx.day`，老板拍板 (d)）：字节可从**更晚**的目录里取证。
        "cover_semantics": True,
        "cover_probe": "tencent_day",
        "cover_fwd_days": 45,
        "cover_meta_fallback": False,       # 同 idx.day：窗口制 + count 封顶 ⇒ 只认字节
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
    # ── 东财**窗口族**三张（2026-11-11 登记，DEF-20261110-63）────────────────
    #
    # 🔴 为什么改了上面那条"刻意不登记"的决定：不登记的代价是**判据结构上永远判不到**
    #    （RW-1 从本表推导域与规则）—— 而"判不到"与"判错"一样危险，因为没人知道它没被管。
    #    正确的做法是**登记 + 把判据强度写实**，而不是留白：
    #      · 它们的日期列是 `free_date`（解禁日）/`end_date`（报告期末）/`ex_date`（除权日），
    #        **都不是请求日**；原始层目录键是**请求日** ⇒ 拿这些列逐日对照 = 一片假红（原注释的顾虑成立）；
    #      · 所以这里用 `period_keyed=True`：**只做"该域落过东西"的存在性判据**，不做逐日对照。
    #        ⚠️ 强度说实话：这条**弱**（它只证明"窗口族在落"，不证明"某个请求日没漏"）。
    #      · 精确判据的正确对照源是 `biz.em_import_log`（`dataset + batch_key + fetched_at`）：
    #        逐 (dataset × 请求日) 核原始层有没有 `<dataset>.gz`。本轮的通用框架
    #        `lake_days()` **不支持按 dataset 过滤**（它按整表取日集合）⇒ 需要一条新的
    #        非日频判据（与 `gpcw_check()`/`etf_check()` 同族的"专用判据"），登记为下一步。
    #    口径提醒：`原始层.py::DOMAINS` 里 `eastmoney` 的文件名就是 `<dataset>.gz`（实测 33 个日目录）。
    *[
        {
            "name": f"eastmoney.{ds}",
            "domain": "eastmoney",
            "key": "",
            "table": table,
            "date_col": "",
            "lake_since": "@INIT",
            "ident_lag": f"{ds}",
            "period_keyed": True,        # 语义="本表不逐日比 lake"（见上）
            "note": "窗口族：lake 只有事件日列（无请求日）⇒ 逐日对照一片假红；"
                    "精确判据须按 em_import_log 的请求日，属 RW-1b 下一步",
            "spec": f"{ds} 窗口族的源响应体（目录键=请求日；lake 侧无请求日列，故只判存在性）",
        }
        for ds, table in (("lockup", "em_lockup"), ("holder", "em_holder"),
                          ("dividend", "em_dividend"))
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
    # TradFi（2026-12-05 接入）：阶段 A 上线日；此前历史以"一次全历史回补"覆盖，
    # 不按日要求原始层（本域没有"逐日重取"的历史窗口）。
    "tradfi": "2026-12-05",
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
    # 池/调样公告：**2026-11-05 起该域是两条命令**（落地 + 补落，见 BACKFILL["pool"] 的说明）
    # ⇒ `budget_s` 必须 ≥ 两条 `timeout_s` 之和（240+90=330），否则第 2 条永远"域总预算用尽"
    # （补落跑不到 ⇒ 缺口照旧）。400 与 `日更机械` b1 传的 `--timeout 400` 对齐：那个参数是
    # **每域**预算、优先级高于本表 ⇒ 本表只对"手工跑 `补拉原始层.py`（不带 --timeout）"生效。
    "pool": {"budget_s": 400, "lookback_days": 400},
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

# ── "最近一个已收盘交易日" —— 给**只能取最新 session 快照**的域钉目标日 ──────────
#: ETF 收盘时刻（与 `落地\ETF日更.py::ETF_CLOSE_HHMM` 同源；改一处要改两处）
ETF_CLOSE_HHMM: tuple[int, int] = (15, 30)
#: 交易日历（与 `交易日历.py::DEFAULT_PATH` **同一个权威文件**）
CALENDAR_CSV: Path = _ROOT / "元数据" / "交易日历.csv"

#: 开市日缓存 `(升序 YYYYMMDD 列表, 日历覆盖到的最大 cal_date)`
_CAL_CACHE: tuple[list[str], str] | None = None


def _calendar_open_days() -> tuple[list[str], str]:
    """→ `(全部开市日升序 YYYYMMDD, 日历覆盖到的最大 cal_date)`；读不到 → `([], "")`。

    用 **stdlib csv** 读而不是 `交易日历.read_calendar`（那是 pandas）：本模块被
    `日更机械.py --plan` 这类**纯判据路径**导入，不该为一个日期把 pandas 拖进来。
    读失败**不抛**（配置模块不许因为一个日期把整条补拉链搞挂），调用方退回周末规则。
    """
    global _CAL_CACHE
    if _CAL_CACHE is None:
        try:
            with CALENDAR_CSV.open("r", encoding="utf-8-sig", newline="") as fh:
                rows = list(csv.DictReader(fh))
            opens = sorted(str(r["cal_date"]).strip() for r in rows
                           if str(r.get("is_open", "")).strip() == "1")
            last_known = max(str(r["cal_date"]).strip() for r in rows)
            _CAL_CACHE = (opens, last_known)
        except Exception:  # noqa: BLE001 - 日历缺失/缺列/编码坏 ⇒ 退回周末规则
            _CAL_CACHE = ([], "")
    return _CAL_CACHE


def last_closed_session(now: datetime | None = None) -> str:
    r"""最近一个**已收盘交易日**的 ISO 日期（`YYYY-MM-DD`）—— 补拉链要给 `--end` 的那个日子。

    为什么不直接用 `落地\ETF日更.py::default_end()`
    ----------------------------------------------
    `default_end()` 刻意**不引交易日历**（对 bfq/qfq 重跑无害：多拉一遍而已）。但
    **批次行情通道（`--day-source batch`）只能拿到"源侧最新一个 session"的快照**，
    而 `parse_batch()` 用 `field[30]`（源时间戳）与目标日**逐字符比对**（日期闸）：
    目标日 ≠ 快照所属日 ⇒ **整批 `skipped_date` ⇒ 0 行 ⇒ rc=1**。
    ⇒ 节假日早晨若只按"退一天 + 退周末"，目标日会落在**节假日**上（源侧没有那天的 bar），
    每年国庆/春节/清明等约 10 个晚上会**假红**。这里用日历取"≤ 该日的最后一个开市日"，
    与源快照必然同日 ⇒ 该步在"没有新数据"的夜里是**干净的 rc=0 / 0 新增**。

    规则（与 `default_end()` 同源的**前半段**，再叠日历）：
      ① 调用时刻 `< 15:30` ⇒ 先把日子退一天（今天没收盘，不可能有今天的 bar）；
      ② 日历**覆盖到这一天**（`日子 ≤ 最大 cal_date`）⇒ 取日历里 ≤ 它的最后一个开市日；
      ③ 日历读不到 / 不覆盖这一天（过期未刷）⇒ 退回 `default_end()` 同款
         "退一天 + 退周末"（失败可见：目标日错 ⇒ 日期闸挡下数会被打印出来）。

    ⚠️ 本函数**只决定"钉哪一天"**，不放宽任何守卫：`ETF日更.py` 那条
    「`--day-source≠tx` 必须同时给 `--end`」的 fail-closed 守卫一字未改。
    """
    now = now or datetime.now()
    d = now.date()
    if (now.hour, now.minute) < ETF_CLOSE_HHMM:
        d -= timedelta(days=1)
    ds = d.strftime("%Y%m%d")
    opens, last_known = _calendar_open_days()
    if opens and last_known and ds <= last_known:
        i = bisect_right(opens, ds) - 1
        if i >= 0:
            return datetime.strptime(opens[i], "%Y%m%d").date().isoformat()
    while d.weekday() >= 5:                      # 兜底：与 default_end() 完全同款
        d -= timedelta(days=1)
    return d.isoformat()


#: 每域的补拉入口（**复用各域已有的补漏命令**，不另写拉取逻辑）。
#: 占位符：{PY} / {DAYS} / {END} / {START}（由 补拉原始层.py 填）。
#: ⚠️ 个别域在**导入时**就把日期算成字面值（`etf` 的 `--end` = `last_closed_session()`）：
#:    批次行情通道只认"源侧最新一个 session"，而 `{END}`/`{START}` 是自然日（今天/今天-N），
#:    对它是错的（03:30 时"今天"还没收盘）。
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
        # 🔴 **2026-11-05（DEF-20261105-04 根因修）：拆成「落地 + 补落」两条。**
        #   病灶（代码级）：`落地/中证调样公告落地.py` 只写 `元数据/中证调样公告/`、
        #   **不落原始层**（其 docstring §原始层 第 1 条的既有口径："元数据目录本身就是
        #   原件存档，再落一份是纯冗余"），而 2026-10-18 老板拍的判据
        #   （`池库体检.csi_rebuild_inputs_check` / 本域 RW-5）要求"本地有的重建输入，
        #   原始层必须有副本" ⇒ 两条口径互斥 ⇒ **每晚 03:5x 落地完就新增缺口**。
        #   实测（2026-11-05）：03:52 落地新增 详情 20 份 / 附件 12 份，而 02:20 还是
        #   542/542 与 208/208 全对平（当夜人工补过一次）⇒ 缺口每天原地再生，
        #   全靠人记着跑 `补落调样公告.py`（判据红了才有人动手 = 不可接受）。
        #   修法 = 把补落挂进**同一条链**（不新建计划任务、不新增写锁域）：落地跑完当夜就补齐。
        # ⚠️ 第 1 条的 `timeout_s` **必须给第 2 条留预算**：下游 `补拉原始层.py` 用
        #   `left = min(该命令上限, 域总剩余)`，第 1 条吃满 400s 时第 2 条会直接
        #   "域总预算用尽"跳过 —— 那等于没修。300+90 ≤ 400 是这条链成立的前提
        #   （`LIMITS["pool"]["budget_s"]=400` 已同步）；补落无缺口实测 0.33s、有 28 份约 1s
        #   （本地读字节 + gzip + sha256，不联网）⇒ 90s 余量很宽。
        #   300s = "给落地留尽量多、又不饿死补落"的上界：落地每晚下载量就受它限制
        #   （实测 240s ≈ 详情 17 + 附件 11 份；存量还有 1600+ 份没爬完 ⇒ 别压太小）。
        "cmds": [
            {"cmd": ["{PY}", r"scripts\v2\落地\中证调样公告落地.py"],
             "timeout_s": 300,
             "note": "调样公告原件（含 2010~2019 附件官网已丢的缺口，不可再生）"},
            {"cmd": ["{PY}", r"scripts\v2\落地\补落调样公告.py", "--only-missing"],
             "timeout_s": 90,
             "note": "把刚落进 元数据/ 的详情/附件/锚点补落原始层（幂等；无缺口 <1s）"},
        ],
        "note": "落地（写本地）→ 补落（写原始层）必须同轮，否则缺口每天再生",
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
        # 🔴 2026-11-14 修（b1 的 etf 步连红）：原先**不带参数** ⇒ 吃脚本缺省 `--days 30`
        #   ⇒ 每晚对 2,695 只各发 bfq+qfq 两条请求（实测 planned_requests=3,237），撞上
        #   腾讯族 WAF 挑战页后按 `CHALLENGE_ABORT_N` 熔断中止：2026-11-14 03:58 那轮
        #   `challenges=5 / aborted=true / pulled=1,234 / unreached=1,407 / rc=1`，只落了
        #   109 个文件 ⇒ b1 判 `bad_rc` 红（连带 b2/b3 的软依赖链）。
        #   ⇒ 修法两条：①窗口收到 `lookback_days=1` 的本来语义（只补最近 1 天，不再扫 30 天）；
        #     ②走**批次行情**通道（`--day-source batch`，qt.gtimg.cn 一条 URL 一批、全池 ~23 次
        #       请求、独立配额与冷却，不碰 bfq/qfq 的三台主机的挑战页配额）。`bq` 槽位同样
        #       被 RW-1c 的 `ident_lag="{ts_code}.day.*"` 认账（实测 11-13 目录内 bfq 738 +
        #       bq 1,205 + em 4 = 1,947 份）。
        #   ⚠️ 17:00 的 ⑥c 主链**不变**（仍是 tx/bfq+qfq 全窗口）——本改动只动凌晨补拉这一条。
        # 🔴 2026-11-15 修（上一条修完仍**每晚 rc=2**）：`--day-source batch` 没带 `--end`
        #   ⇒ 撞上 `ETF日更.py:1475` 的 fail-closed 守卫（`--day-source≠tx` 必须钉住目标日）
        #   ⇒ 0.4s 直接 `return 2`，11-14 之后 etf 一天都没补上（`机械_rawbackfill_
        #   20261115-033002.json` b1 原文：`etf 26528→26528 +0 0.4s rc=2`）。
        #   修法 = **在调用侧**算出目标日（`last_closed_session()`：最近一个已收盘交易日），
        #   **守卫一字不改**（加 `--end last` 这类哨兵 = 让脚本自己猜日 = 放宽 fail-closed，不批）。
        #   batch 通道只能取"源侧最新一个 session"的快照，`parse_batch` 又拿 `field[30]`
        #   与目标日逐字符比对 ⇒ 钉错日 = 整批被日期闸挡下（所以必须用交易日历，不能只退周末）。
        "cmd": ["{PY}", r"scripts\v2\落地\ETF日更.py",
                "--days", "1", "--day-source", "batch",
                "--end", last_closed_session()],
        "note": "重跑最近 1 个**已收盘交易日**并落原始层（批次行情 bq；bfq/qfq 主链在 ⑥c）",
    },
}

#: 永久不补的存量（老板 2026-10-13 明确）：公告域的历史一律不回补
NEVER_BACKFILL: dict[str, str] = {
    "ann": "老板 2026-10-13 明确：公告存量历史成本过高，不补；只从上线日起覆盖",
}
