# A-data · 一屏入口

> **作品集导览（AI-agent 工程方向）**：先看 [docs/PORTFOLIO.md](docs/PORTFOLIO.md) —— 一屏 pitch、架构图、复核过的关键数字、必读 5 条路径、3 分钟演示与 AI-agent case study。

- **是什么**：由 AI agent 团队长期运营的量化研究与交易系统 —— 三层数据湖（原始 → 事实 → 10 个 DuckLake）+ Rust 回测引擎 + 实盘容器 + AI-agent 治理层（`AGENTS.md` / 25 skills / 3 模式 `staff·dev·prod` / 子代理协作 / 88 域门禁 / 每日复盘）。
- **架构（一图）**：数据层 → 策略/回测 → 实盘容器 → AI-agent 层（Mermaid 架构图见 [docs/PORTFOLIO.md §2](docs/PORTFOLIO.md#2-架构)）。
- **3 分钟演示**：`python apps/research_lab/model_picker.py --self-test` → `python apps/live_crypto/tests/test_w83_live_fixes.py` → `python scripts/v2/质检/门禁.py --dry-run --full`（详见 PORTFOLIO §5；全部离线、无数据无 key）。
- **数字**（2026-12-31 本树重算）：1,703 commits · 1,635 tracked files · Python 674 文件/373,202 行 · Rust 67 文件/85,672 行 · 25 skills · 47 篇 agent docs · 88 门禁域 · 740 个 Rust `#[test]` · 183 个 Python 测试文件（复算口径见 PORTFOLIO §3）。
- **AI-agent 层入口**：[`AGENTS.md`](AGENTS.md)（必驻层）· [`.agents/skills/`](.agents/skills/)（25 技能）· [`.agents/docs/投资系统总纲.md`](.agents/docs/投资系统总纲.md)（§6 三模式）· [`.agents/skills/team-collab/SKILL.md`](.agents/skills/team-collab/SKILL.md)（协作协议）· [`.agents/docs/实盘容器化.md`](.agents/docs/实盘容器化.md)（实盘/事故档案）。

---

## 内部运维手册

> 以下为项目原始 README 正文（内部运维细节，内容未改动）。

---

# A-data 分钟库

A 股分钟级行情数据库（事实层 Parquet + **十个在役 DuckLake**：业务层 / 财务 / 指数 / 股票池 / 指标 / 加密 / 公告 / 研报 / 期货 / TradFi 永续）。**现行系统 = v2 单层**：

| 层 | 定位 | 内容 | 覆盖 |
|:--|:--|:--|:--|
| **v2 活层** | 生产主线 | `D:\A-data\fact\`（月分区事实层）+ **十个在役 DuckLake**：`ducklake\`（业务层）+ `ducklake_fin\`（财务）+ `ducklake_idx\`（指数日线）+ `ducklake_pools\`（股票池）+ `ducklake_ind\`（指标）+ `ducklake_crypto_v2\`（加密）+ `ducklake_ann\`（公告）+ `ducklake_rep\`（研报）+ `ducklake_fut\`（期货）+ `ducklake_tradfi\`（TradFi 永续）| 至最新交易日 |
| **回测冻结层**（**已退役删除**，2026-09-29） | 曾为静态冻结（不参与日更） | `ducklake_bt\`（前复权 5/15/30/60min + 日线，**曾 22.16 GB**）——职责由「业务层双视图现场装配 + `D:\A-data\fact\xdxr\` 事件表」承接，见 §1 `ducklake_bt` 行 | — |

> 🗄️ **v1 冻结层已于 2026-09-22 退役删除**（`parquet\1min\` 62.3 GB / 5841 文件 / 3,529,767,283 行、
> `minute.duckdb`、`scripts\{拉取,聚合,校验,监控}\`、建设期进度汇报与拉取状态；5/15/30/60min 派生目录 9/19 已删）。
> 全量备份与校验记录（**历史**）：`E:\A-data_backup\v1_退役_20260922\`（**2026-10-30 实测已整棵删除**）、`工作区\v1退役_20260922\`。
> 本文以下内容全部为 v2。

---

## 1. 数据资产

### v2 活层（现行生产层）

| 库 / 目录 | 内容 | 规模（行数/体积 = 2026-10-03 实测；「至」= 数据日） |
|:--|:--|:--|
| `D:\A-data\fact\1min\` | 事实层原始 1min：历史月 `data.parquet` + 当月日切片 | 3,541,222,637 行，至 2026-11-06 |
| `D:\A-data\fact\adj_factor\` | 复权因子年文件 | 15,481,807 行，至 2026-11-06 |
| `D:\A-data\fact\xdxr\` | **除权除息事件表**（2026-09-29 新增，回测**会计层**的输入）：年文件 37 分片，字段 `ts_code, ex_date, category, div_per_share, send_per_share, pei_per_share, pei_price`（金额/股数均**每股**口径，源为每 10 股已 ÷10）；由 `scripts\v2\落地\复权因子xdxr.py --落地事件` 落地；⚠️ `ex_date` 含已公告未实施的未来事件，消费侧按 `ex_date <= 回测日` 过滤 | 66,867 条 / 5,456 只 / 1990-03-01 ~ 2026-10-15（含现金分红 54,231 / 送转 12,495 / 配股 988，2026-10-03 实测） |
| `ducklake\` | **DuckLake 业务层**（2026-09-28 起，原 `minute_v2.duckdb` 152 GB 单文件已迁移退役）：`catalog.db`（SQLite，必须 WAL）+ `data\*.parquet`；`minute_1_adj`（后复权）＋ `minute_5/15/30_adj`、`day_adj` 物化表；视图 `minute_60_adj`（60min）、`week_adj`（周K）、`raw_1min`、`raw_adj_factor`；`import_log` 记账；`stock_universe` / `factor_gap` / `quality_events` 元数据表 | 88.3 GB，数据至 2026-11-06 |
| `ducklake_ind\` | **指标库 lake**（2026-09-29 迁，原 `indicators.duckdb` 已于 2026-09-29 删除）：`ind_day` / `ind_30min`（15/5/1min 按需）＋ `ind_log`；指标 MACD(12,26,9)/KDJ(9,3,3)/RSI(6,12,24)/ATR(14)；`build-ind` 默认产出（`--out` 为 lake 目录）；**消费查询直连本目录，`mirror\` 镜像已退役** | 11.2 GB，数据至 2026-11-06 |
| `ducklake_fin\` | **财务库 lake**（2026-09-29 迁，原 `financial.duckdb` 已于 2026-09-29 删除）：`tsh_*` tushare 九表冻结基线（止 2026-09-19）；`src_gpcw` 通达信期文件 120 期原始层；`dic_gpcw_item` 字典；`v_gpcw_core` 核心视图；`ind_calc` 39 个自产指标；`ann_*` 公告事件；`ann_pdf_files` PDF 索引；`fin_ttm_ev`/`fin_share_ev`/`fin_point_meta` 财务时点事件表（2026-09-28 直连改造新增，口径正本 `apps\strategy\fin_sql\fin_point_views.sql`，由 `scripts\v2\落地\财务时点事件落地.py` 重建） | 1.7 GB（21 表；旧库 2.0 GB） |
| `ducklake_pools\` | **股票池 lake**（2026-09-29 迁，原 `pools.duckdb` 已于 2026-09-29 删除）：`pools`（池元数据 kind=static/rule + provenance）/ `pool_members`（**区间制成员** valid_from~valid_to）/ `pool_log`（变更留痕）/ 侧表 `index_cons_history`、`np_growth2*_intervals` / 视图 `v_pool_now`；由 `strategy pool` CLI 管理（12 子命令，`--db` 默认即本目录），策略 `CONFIG.universe = ["pool:<名>"]` 一行引用；在役 45 池（2026-10-19 实测 `strategy pool list --json`；真时点：`all_listed`/`mainboard`/`csi800_mainboard`/中证宽基族 `csi300_pit`·`csi500_pit`·`csi800_pit`·`csi1000_pit`·`csi_a500_pit`/预增池 `np_growth2_mainboard`·`np_growth2v2_mainboard`/**B2 专用池 `b2_lowvol_800`**（2026-10-01：中证800真时点 ∩ 上月末60日波动率∈(1.2%,3%)，月度调仓）/ETF 池族）；逐日成分 = `universe_mode="daily"` → `bars.in_universe`；体检/台账 `scripts\v2\质检\池库体检.py` | 2.4 MB（2026-10-03 实测 40 池 / 77,426 区间行） |　**2026-10-10 追加 ETF 池族**（规则池，参数在 `元数据\etf_pools\`：`etf_all` 2,514 / `etf_liquid` 597 / `etf_industry` 60；2026-10-19 实测共 45 池；数据 = `D:\A-data\fact\etf\`，见 `.agents\docs\ETF域迁移与池子系统.md`）|
| `ducklake_idx\` + `D:\A-data\fact\index_day\` | **指数日线库**（2026-09-25 新增，2026-09-29 迁 lake）：19 只 = 9 宽基 + 10 中证行业（上证指数 1990-12-19 起）；`idx_day` + `index_universe` + `import_log`；视图 `raw_index_day`、`week_idx` 周K；腾讯 fqkline 免费源，独立库与业务层并行互不影响 | 97,171 行，至 2026-11-06 |
| `ducklake_crypto_v2\` | **加密库 lake**（2026-10-02 新增，（`lakedb.LAKES` 第 6 条；**在役 10 个 lake** 之一），`key=crypto`）：`kline`（K 线 symbol×freq×ts）/ `funding`（资金费 per-8h）/ `open_interest`（持仓量）/ `long_short`（多空比三口径）/ `taker_ratio`（主动买卖量）/ `symbol_meta`（标的静态信息）/ `import_log`（幂等账本）/ `fingerprint_log`（内容指纹账本，2026-10-04 新增）/ `metrics_5m`（5m 指标归档，2026-10-19）/ **`daily_universe`**（当日标的清单）/ **`funding_effective`**（资金费生效口径）；Binance U 本位永续免费公共源（**无需 API key**，**必须走代理**）；落地 `scripts\v2\落地\加密日更.py`，CLI `md_tools crypto status\|query\|overview`，质检 `scripts\v2\质检\加密质检.py`（已挂门禁）；**独立成域，不与 A 股混合**——UTC naive 时间、日频 = UTC 日、绩效年化 365（A 股 244），回测走 `strategy backtest --market crypto`。⚠️ 持仓量/多空比/主动买卖量交易所**只保留最近 30 天** | **668 标的 / 11 张表**；规模**随日更增长**（实时见 `md_tools crypto status`；2026-12-27 实测 1,022,900,895 行，1m/1h/1d 口径、不含 5m/15m/30m） |
| `ducklake_rep\` | **研报库 lake**（2026-10-12 新增，（`lakedb.LAKES` 第 8 条；**在役 10 个 lake** 之一），`key=rep`）：`rep_master`（东财研报中心**全市场按日枚举**，1 行 = 1 篇，唯一键 `rep_id`＝infoCode）/ `rep_import_log`（逐日账本：源声明 `hits` vs 实存）/ `rep_md_index`（正文 markdown 索引）+ 5 张派生（`rep_daily_stats` / `rep_stock_daily` / `rep_org_daily` / `rep_eps_revision` / `rep_theme_daily`）；落地 `scripts\v2\落地\研报日更.py` + `研报汇总.py`，规则层 `scripts\v2\研报规则.py`；正文 markdown 正本 `rep_md\`（+ `rep_sum\` 日汇总）；质检 `scripts\v2\质检\研报质检.py`（R1~R8，已挂门禁）；CLI `md_tools rep status|query|summary|find`；**独立成域**，日更挂 DSH「研报域日更 22:40」独立任务 | 137 篇 / 2 个发布日（2026-10-12 建库当日实测） |
| `ducklake_ann\` | **公告库 lake**（2026-10-05 新增，（`lakedb.LAKES` 第 7 条；**在役 10 个 lake** 之一），`key=ann`）：`ann_master`（全量公告元数据，1 行 = 1 条，唯一键 `ann_id`＝PDF 文件名数字）/ `ann_import_log`（逐日账本 + **完整性门**：源声明 `totalAnnouncement` vs 实存，容差 0.2%）/ `ann_md_index`（正文 markdown 索引）；落地 `scripts\v2\落地\公告日更.py`（巨潮 cninfo 全量公告，**日更 ⑧c 步**）+ `公告事件派生.py`（**投影** → `ducklake_fin.ann_forecast/ann_express/ann_disclosure`，下游契约不变；旧 `财务公告流.py` 已退役）；**正文 markdown 持久层** `ann_md\<YYYY>\<YYYY-MM-DD>\<ann_id>.md` + 同日 `_index.md`（AI 读一天公告的入口）；质检 `scripts\v2\质检\公告质检.py`（A1~A7，已挂门禁，A7 判**注册表三处同构**）；`md_tools status` 第 9 节 `ann`（只报不判）。⚠️ `pageSize` 硬固定 30/页、**`ann_date` = 源分组日**（≠上传时刻日）、翻页**不能信 `totalpages`**、**单查询最多 100 页/3000 条**（已按 `plate` 三分区绕过） | 2026-10-05 新增；**2026-10-06 交付：111,177 行 / 67 个交易日**（0715~1002 全窗口）、正文 md 2,500 篇、门禁 15 域全绿 |
| ~~`ducklake_bt\`~~ | **回测冻结 K 线库 —— 已退役删除**（2026-09-29；2026-09-27 新增 → 2026-09-29 迁 lake 并逐表对拍 PASS，**曾 22.16 GB**）：`day_qfq`（2009 起供预热）/ `min5/15/30/60_qfq`（2016 起）+ `qfq_factor` + `stock_universe` + `meta`（`day_qfq` 曾 14,673,637 行 / `min5_qfq` 曾 534,803,390 行，对拍记录 `工作区\数据库DuckLake化_20260929\对拍记录_bt.md`）；口径 `qfq = 后复权 ÷ f_end`（每码全年份因子末值），锚定 2026-09-24。**退役理由**：它冻的是**前复权视图**（不可复现、改区间就改价）；行业做法是冻不可变事实 = 原始价 + 因子 + 公司行为表 —— 事实层 + `ducklake\raw_adj_factor` + `D:\A-data\fact\xdxr\` 已齐备，业务层覆盖更广（分钟 2009-01-05 起）且现场装配 1.6s。建库/验证脚本归档 `工作区\回测复权口径_20260929\_退役归档\`；`bars="kline"` 已 fail fast | 已删除（F 盘可用 624.6 GB） |
| `报告\回测\` | 回测产物区：`<策略名>\<运行时刻>_<区间>_<模式>\` 每轮 9 件套（metrics/run/report/trades/equity/benchmark/performance.png/decisions/state），检索 `python -m strategy runs list [策略名] [--json]`（**须在 `E:\A-data\apps` 下运行**）；规范正本 `.agents\docs\回测产物规范.md`；不入 git | 2026-09-24 新增 |
| `ann_md\` + `ann_pdf\` | **公告正文两层**（2026-10-05 起）：`ann_md\` = **持久层**（markdown，AI 可读，目录说明见 `ann_md\README.md`，长期保留）；`ann_pdf\` = 临时中间物（PDF，按季清理文件、索引永久在 `ducklake_fin.ann_pdf_files`） | — |
| `G:\A-data_snapshots\` | **整仓快照备份区**（2026-09-27 新增，G 盘 3 TB）：`<stamp>\repo\` 仓库树镜像 + `_snapshot.json` 清单 + `_COMPLETE` 标记；由 `md_tools backup snapshot\|list\|prune\|verify` 维护——硬链接去重（内容未变零成本）+ 时间桶保留 + 空间守卫；light 档（**2026-10-19 实测 80,387 文件 / 逻辑 61.35 GB**；🔴 **业务层 10 个 `ducklake*` 自 2026-10-17 起不进任何档**＝ `backup.rs::EXCLUDE_PREFIXES` —— 现行「进档」= **D 盘 `raw` + `fact` + E 盘资产**，**恢复 = 回拷 + 重建业务层**；旧读数「11,583 文件 / 174.9 GB 逻辑」是 2026-10-03「9 lake 全在 light 档」时代的样张，**已作废**；`ducklake_bt` 2026-09-29 退役删除）；**触发机制（2026-09-29 改）**：数据写方收尾即自动触发 `backup auto` 判定——Rust `build-biz`/`build-ind`/`strategy pool` 写命令 + Python `scripts\v2\落地\` **18 个脚本 25 处** `notify_backup()`（写完才调、锚点变了才打），另有 Windows 计划任务「A-data backup auto」逐时兜底；方案正本 `工作区\数据库审计与备份_20260927\快照备份方案_20260927.md` | 2026-09-27 新增 |

> 本表行数/体积为 **2026-10-03 实测**（GB/MB 按 1000 进制）；「至」= 数据日（**2026-11-06 实测**），行数与交易日数随日更增长，
> 实时判读用 `md_tools.exe status`（基准 = 事实层最新日）。

**v2 口径**：
- 价格为**后复权**（`原始价 × adj_factor`）；派生频率时间戳 = **桶结束时刻**
  （5min 首根 label=09:35 含集合竞价根；60min = 10:30/11:30/14:00/15:00）
- 北交所 15:01+ 盘后根并入当日尾根；amount 为 NULL/负时归 0

## 2. 查询方式

```python
import sys; sys.path.insert(0, r"E:\A-data\scripts\v2")
from lakedb import lake_attach          # 10 个在役 lake 的统一挂载层（注册项 **11 条**，含已退役的 bt；ADATA_DB_MODE=legacy 回落旧单体库）

con = duckdb.connect()                  # 内存库；内部 LOAD ducklake + LOAD sqlite
lake_attach(con, "biz", ro=True, use=True)     # 业务层 → USE biz
lake_attach(con, "ind", ro=True, use=False)    # 指标库 → ind.<表> 前缀；fin/idx/pools/crypto 同理
con.execute("PRAGMA preserve_insertion_order=false")
con.execute("SELECT * FROM minute_15_adj WHERE ts_code='600519.SH' ORDER BY trade_time").fetchdf()
con.execute("SELECT * FROM minute_60_adj WHERE ts_code='600519.SH' AND trade_time >= '2026-09-17'").fetchdf()
```

- lake 注册表：`biz`=`ducklake\`（后复权业务层）/`fin`=`ducklake_fin\`/`idx`=`ducklake_idx\`/
  `pools`=`ducklake_pools\`（别名 `pool`）/`ind`=`ducklake_ind\`/`crypto`=`ducklake_crypto_v2\`/
  `ann`=`ducklake_ann\`/`rep`=`ducklake_rep\`/`fut`=`ducklake_fut\`/`tradfi`=`ducklake_tradfi\`/
  `bt`=`ducklake_bt\`（**目录已于
  2026-09-29 退役删除**，注册项暂留、挂载会失败——回测数据源见 §4 策略层行）；
  `ro=True` 只读挂载，写方 `ro=False`；手写等价形态 = `ATTACH 'ducklake:sqlite:<catalog.db>'
  AS <别名> (DATA_PATH '<dir>\data'[, READ_ONLY]) → USE <别名>`

- 单只/短窗口查**业务层**（快 2~34 倍）；大时间窗全市场扫描查**事实层** `D:\A-data\fact\1min\`（快 ~10 倍，分区剪枝）
- 指标现算（任意频率/标的/区间，不进库）：`md_tools.exe query-ind --freq 5min --codes 600519.SH --start 20260901 --end 20260918`
- 大结果集先 `PRAGMA preserve_insertion_order=false` 并设 `memory_limit`

**加密域**（`ducklake_crypto_v2`，独立 CLI，与 A 股同契约同风格）：

```bash
set MD=E:\A-data\scripts\md_tools\target\release\md_tools.exe
%MD% crypto status                       # 各表水位/滞后（只读不联网；「落后」按更新节奏判，缺省 26h）
%MD% crypto overview                     # 市场总览：最新价/24h/资金费+年化/持仓量/多空比/主动买占比
%MD% crypto query --symbol BTCUSDT --freq 1m --start 2026-10-01 --end 2026-10-01 --out bars.parquet
```

```python
lake_attach(con, "crypto", ro=True, use=True)   # 或 Python 直连（UTC naive 时间戳）
con.execute("SELECT * FROM kline WHERE symbol='BTCUSDT' AND freq='1m' ORDER BY ts").fetchdf()
```

- ⚠️ 三条硬边界：时间 **UTC naive**（日频 = UTC 日，与 A 股交易日**正交**）·
  资金费 **per-8h 小数**；年化 = `rate × 3 × 365` 是**「per-8h 费率」的年化换算**（⚠️ **结算周期不都是 8h** ——
  Binance 会在高波动期把某些合约调成 **4h**，实测 20 只里 3 只是 `[0,4,8,12,16,20]`、一天 6 次 ⇒ **要准确必须用
  `--funding` 真实费率表**；`--funding-rate` 固定费率路径假设 8h，对 4h 合约**少收一半**） ·
  持仓量/多空比/主动买卖量**交易所只留最近 30 天**
- 回测：`strategy.exe backtest --market crypto ...`（年化 365、支持做空与杠杆、按费率表**实际时刻**结资金费
  （真实表 4h/8h 都有；固定路径按 00/08/16 槽位）、逐 bar 强平）；
  **资金费三选一**：`--funding <parquet>`（真实费率表，`crypto query --dataset funding` 导出）/
  `--funding-rate 0.0001`（固定）/ `--no-funding`；`crypto.funding_mode` 标出用的是哪种口径

## 3. 日常运维

> 完整顺序与参数见 `.agents\docs\高频任务配方.md`。**自动化载体（2026-11-03 起，取代早期「DSH 会话定时任务」口径）**：
> ① **数据日更 = DSH 原生插件 `apps\dsh_data_daily\`**（独立调度器 + 仪表盘），**唯一真相 = 它的 `tasks.json`**：
> **17 个任务（2026-12-27 实测）**：`daily-ingest` 17:00 周一到五（`0 17 * * 1-5`）· `derive-0130` 01:30（`30 1 * * *`）·
> `derive-1830` 18:30（`30 18 * * *`）· `rawbackfill` 03:30（`30 3 * * *`）· `pools` 09:00（`0 9 * * *`）·
> `futures` 17:40 周一到五（`40 17 * * 1-5`）· `research` 22:40（`40 22 * * *`）·
> `crypto-batch` 08:30（`30 8 * * *`，加密取数）· `crypto-fact` 10:40（`40 10 * * *`，加密事实链 b1~b4+b7~b9）·
> `crypto-archive-1400` 14:00（`0 14 * * *`，b5/b5b/b6）· `crypto-retry-1515` 15:15（`15 15 * * *`，带闸重试）·
> `backup-auto` 23:40（`40 23 * * *`）· `backup-raw` 周日 05:30（`30 5 * * 0`）· `crypto-online-c8` 周日 03:00（`0 3 * * 0`）·
> `crypto-meta-fresh` 周日 04:10（`10 4 * * 0`）· `review-ingest` 每 30 分钟（`*/30 * * * *`，会话归档 + 操作入账）·
> `runs-archive-plan` 02:20（`20 2 * * *`，回测 runs 归档计划·只读）；
> ② **质检式更新 = DSH 定时任务**（02:10 每日质检 · 03:00 每日复盘，按 dev/prod 两模式复盘刚过去的一天）。
> 🔴 **`A-data *` 命名的 Windows 计划任务全部 Disabled 是预期状态、不许重建**（会与插件双跑抢写锁）。
> 实况查询：`%PY% scripts\v2\日更机械.py --plan`（编排器视角）/ 插件仪表盘（载体视角）；判据 = `日更自动化体检.py` ⑦/⑬b'。

十步串行：`分钟腾讯日更` → `通道巡检` → 因子（`复权因子xdxr.py` 延续模式，2026-09-29 起免费主链）
→ `build-biz --date` → `派生频率落地` → `指数日线腾讯` → **`加密日更`（⑥b，独立域）** → `build-ind day/30min` → 财务域四步 → `财务时点事件落地`
→ **整仓快照**（`backup snapshot` + `backup verify`，**固定在 ⑧ 之后**；写方收尾会自动触发 `backup auto` 判定，**⑨ 步仍是正式快照点**）→ **`lake-maintain` lake 维护**（过期快照 + 清理无引用数据文件）→ 质检（`run_all` T1~T10 + `加密质检` + `健康检查` + `财务质检`）。
（**⑨b `mirror --verify` 镜像刷新已退役**，2026-09-29：指标消费直连 `ducklake_ind\`，MVCC 无需镜像。）

> **⑥b 加密域与 A 股完全独立**（自有源/自有 UTC 日历/自有 lake）：它失败**不阻断** A 股十步，
> 反之亦然；`md_tools status` 的 `crypto` 节也**只报不判**（两个故障域不串线）。
> ⚠️ 加密源**必须走代理**（直连 DNS 被污染），且**不需要任何 API key**。

关键命令（v2 自包含环境 `E:\A-data\.venv\Scripts\python.exe`）：

```bash
set PY=E:\A-data\.venv\Scripts\python.exe
%PY% E:\A-data\scripts\v2\落地\分钟腾讯日更.py            # ① 分钟免费源日更（缺失日自动回补）
%PY% E:\A-data\scripts\v2\质检\通道巡检.py                # ② 四通道探活
%PY% E:\A-data\scripts\v2\落地\复权因子xdxr.py            # ③ 因子主力：xdxr 延续模式（2026-09-29 起免费主链，校准 96.8%）
%PY% E:\A-data\scripts\v2\落地\复权因子落地.py --日期 20260918   # ③旧 tushare 链（代理到期已退役；注意是 --日期）
E:\A-data\scripts\md_tools\target\release\md_tools.exe build-biz --date 20260918   # ④ 复权入库
E:\A-data\scripts\md_tools\target\release\md_tools.exe build-biz --date 20260918 --force   # 重拉已入库日的重导
%PY% E:\A-data\scripts\v2\落地\派生频率落地.py            # ⑤ 派生频率对账补齐（幂等）
E:\A-data\scripts\md_tools\target\release\md_tools.exe archive-month --ym 202609   # ⑤b 月归档（次月首个交易日执行，2026-10-08 归档 202609）
%PY% E:\A-data\scripts\v2\落地\指数日线腾讯.py            # ⑥ 指数日线（ducklake_idx lake，缺日自动回补）
%PY% E:\A-data\scripts\v2\落地\加密日更.py                # ⑥b 加密域（ducklake_crypto_v2，独立；缺省补最近 3 个 UTC 日；逗号列表要加引号）
E:\A-data\scripts\md_tools\target\release\md_tools.exe build-ind --freq day --date 20260918    # ⑦ 指标
E:\A-data\scripts\md_tools\target\release\md_tools.exe build-ind --freq 30min --date 20260918
%PY% E:\A-data\scripts\v2\落地\财务免费源日更.py          # ⑧a 财务免费源（gpcw）
%PY% E:\A-data\scripts\v2\落地\财务指标工厂.py            # ⑧b 自产指标
%PY% E:\A-data\scripts\v2\落地\公告日更.py                # ⑧c 公告日更（旧 财务公告流.py 已退役，默认 rc=2 拒跑）
%PY% E:\A-data\scripts\v2\落地\公告事件派生.py            # ⑧d 公告事件派生（ann → fin 投影）
%PY% E:\A-data\scripts\v2\落地\公告PDF归档.py             # （非日更链）公告 PDF 归档，按需 / 季度 --清理
%PY% E:\A-data\scripts\v2\落地\财务时点事件落地.py        # ⑧e 财务 PIT 事件表重放（tsh_* 有变即重建，幂等 ~47s）
E:\A-data\scripts\md_tools\target\release\md_tools.exe backup snapshot   # ⑨ 整仓快照（增量 ≈10 秒级；大变更后首轮实拷可达数十 GB、十余分钟；写方收尾会自动触发 backup auto 判定，本行仍是日更的正式快照点）
E:\A-data\scripts\md_tools\target\release\md_tools.exe backup verify <stamp>   # ⑨ 紧随核验（不过 → 非零退出码）
E:\A-data\scripts\md_tools\target\release\md_tools.exe lake-maintain      # ⑨b lake 生命周期维护（过期旧快照 + 清理无引用数据文件；--key 单选，--dry-run 预览）
%PY% E:\A-data\scripts\v2\质检\run_all.py                # ⑩a 质检 T1~T10（~3 分钟）
%PY% E:\A-data\scripts\v2\质检\加密质检.py                # ⑩a2 加密域质检（离线 C1~C9，秒级；--online 加抽样对拍）
%PY% E:\A-data\scripts\v2\质检\健康检查.py                # ⑩b 健康检查（3 秒）
%PY% E:\A-data\scripts\v2\质检\财务质检.py                # ⑩c 财务链路巡检
%PY% E:\A-data\scripts\v2\质检\门禁.py --full --yes --fast             # ⑩d 全项目门禁（**88 个域**（2026-12-20 实测；以 `门禁.py --dry-run --full` 现量为准）；`--fast` 跳过 1 个域、实际跑 86，非快档另有「数据层质检 T1~T10」。🔴 **2026-11-03 起无旗标不再跑全量**：全量必须 `--full --yes`，无旗标/单独 `--fast` 一律 rc=2 拒绝）：**内存红线（占用 ≤85%）** / 池库体检 / 加密域质检 / 公告域质检 / 研报域质检 / 技能体检 / 数据层健康检查 / **lake 视图路径** / 财务质检（PIT 事件表）/ 落地脚本回归 / 未定义名检查 / 因子组合层 / 策略层测试（22 套件，2026-10-19 实测）/ Rust test / Rust clippy / Rust fmt / 制品新鲜度 / 内容指纹 / 契约兼容性 / 知识库域 / 知识库检索域 / 因子域 / 因子域交付档）
%PY% E:\A-data\scripts\v2\质检\内容指纹.py --days 5     # ⑩e 内容指纹**写模式**（建档/重基线；⑩d 门禁用 --no-write 只比对）
```

- 质检：`run_all.py`（T1~T10，~3 分钟，T8 缺口归因 + T9 口径回归 + T10 统计异常写质量台账）→ 结果写 `_state\质检\`；`健康检查.py`（3 秒）→ `_state\v2_health.json`；`财务质检.py` → `_state\财务\质检.json`
- 故障自检：`质检\缺口归因.py`（事实层 − 业务层差额是否对平）
- ⚠️ **重拉已入库日**（腾讯补拉/回溯）后业务层不会自动跟上，修复配方见 `.agents\docs\已知陷阱.md`（§5 写库/下游重算）

## 3b. 日志（统一日志系统，2026-10-12 起）

> 契约正本 `.agents\docs\日志系统.md`，驱动技能 `log-cli`。
> **一次进程运行 = 一个 JSONL 文件**：`logs\<YYYY-MM-DD>\<YYYYMMDD-HHMMSS>-<pid>-<命令>.jsonl`。
> 人读输出与旧实现**逐字节一致**（`[HH:MM:SS] msg`），落盘与 console 是两个独立 sink；
> 日更十步写方 + 质检/门禁 + Rust 三个程序（md_tools/strategy/sim_train）**全部接入**。
> 日志**进 G 盘快照**（`backup.rs::always_copy` 已钉成实拷：追加写文件与旧快照共享 inode 会污染快照）。
> **回看模块**（2026-10-12 合并）：`scripts\v2\回看.py` = DSH **会话归档**（资产 `dsh_sessions\`）
> + **操作台账**（脚本之外的操作用它兜）+ **四维度复盘**（自动化机会/backlog/效率/踩坑）—— 用于回看操作、找缺陷、自我优化；
> 🔴 **只收 E:\A-data 这一个工作区**的 DSH 记录；采集有两个载体（2026-11-23 实测）：编排器 `derive` 族 **⓪d** 步 + 插件任务 `review-ingest`（每 30 分钟，2026-11-19 加、catchUp=skip）；两者都跑 `回看.py ingest --source all`，按 `since` 增量、重复跑无害但**双载体会各扫一遍**（待收敛，见 `工作区\文档重构_20261123\交付报告_20261123.md` 存疑项）。

```bash
set PY=E:\A-data\.venv\Scripts\python.exe
%PY% scripts\v2\日志.py list --days 2             # 这两天跑了什么、rc 几、多久、体积
%PY% scripts\v2\日志.py stats --days 1            # 汇总 + **失败(rc≠0) / 未收尾(崩溃或被 kill)** 清单
%PY% scripts\v2\日志.py tail latest -n 30         # 最近一次运行的尾部事件（含结构化字段）
%PY% scripts\v2\日志.py grep "失败|Error" --days 3
%PY% scripts\v2\日志.py prune --keep-days 30      # 保留剪枝（默认 dry-run，--yes 才真删）
```

> 排障顺序：先 `stats` 看**失败/未收尾**，再 `tail <run_id>` 看尾部，最后 `grep` 关键词定位。
> 环境开关：`ADATA_LOG=0` 关落盘 · `ADATA_LOG_LEVEL=DEBUG|INFO|WARN|ERROR` · `ADATA_LOG_DIR` 换目录 ·
> `ADATA_CHAIN_ID` 串同一条日更链。判据 = 门禁「日志域质检」（L1~L10 + O1/O2，每条都带必然失败的负例）。

**回看模块（2026-10-12，与 DSH 会话记录合并）—— 被动记录"我对本项目的操作 + 结果" + 会话归档**：
脚本之外的操作用它兜（直接敲的命令、管道查询、改文件、跑门禁）。来源 = DSH 会话轨迹（自带**结果文本**与耗时）
+ PSReadLine 历史 + 已接入脚本的运行；**Windows 计划任务「A-data review ingest」每 30 分钟自动采集**，不需要人管。
会话正文归档在 **[dsh_sessions/](dsh_sessions/)（资产，入快照不入 git；只收 E:\A-data 工作区）**。

```bash
%PY% scripts\v2\回看.py stats --days 7           # 这些天做了什么：按工具/按天/失败清单
%PY% scripts\v2\回看.py list --errors            # 失败的操作 + 参数 + 结果尾部
%PY% scripts\v2\回看.py sessions --limit 20      # 会话清单（归档资产）
%PY% scripts\v2\回看.py show <sid> --head 40     # 看某段会话
%PY% scripts\v2\回看.py 分析                     # 四维度复盘（自动化/backlog/效率/踩坑）
%PY% scripts\v2\回看.py hook status              # 被动采集还挂着吗
```

## 4. 脚本清单

| 层 | 目录 | 说明 |
|:--|:--|:--|
| v2 落地 | `scripts\v2\落地\` | 日切片落地 / 分钟腾讯日更 / 分钟备用通道 / 复权因子落地 / 复权因子xdxr（`--落地事件` 落 `D:\A-data\fact\xdxr\`）/ 派生频率落地 / 指数日线腾讯 / 中证调样公告落地 / 中证成分区间重建 / 指数成分月度落地 / 财务数据落地 / 财务免费源日更 / 财务指标工厂 / 公告日更 / 公告事件派生 / 公告PDF归档（按需，非日更链） / 财务时点事件落地（原 `回测冻结库落地`/`回测冻结库验证` 随冻结库退役，已归档 `工作区\回测复权口径_20260929\_退役归档\`）|
| v2 元数据 | `scripts\v2\元数据\` | 元数据清洗（v2 口径）/ 同步元数据表 |
| v2 质检 | `scripts\v2\质检\` | **门禁（统一入口，2026-10-01 新增）** / run_all + t1~t10 / 健康检查 / 性能验收 / 缺口归因 / 财务质检 / 通道巡检 / **池库体检 / 技能体检 / 新池脚手架** |
| v2 共享层 | `scripts\v2\lakedb.py` | **lake 注册表与统一挂载正本**（`LAKES` + `lake_attach(con,key,alias,ro,use,create)`，Python 侧唯一入口；`scripts\v2\质检\_common.py` 转发它；Rust 侧同构 = `scripts\md_tools\src\main.rs` 的 `LakeSpec`/`lake_attach`）；注册项 **11 条** = biz/fin/idx/pools/ind/crypto/ann/rep/fut/tradfi/bt（**在役 10 个** = biz/fin/idx/pools/ind/crypto/ann/rep/fut/tradfi；`bt` **目录已于 2026-09-29 退役删除**、注册项暂留、挂载即失败，`backup anchor` 对其输出 `-1/-1`）；`ADATA_DB_MODE=legacy` 一键回落旧单体库 |
| Rust 引擎 | `scripts\md_tools\` | `build-biz`（复权入库）/ `build-ind`（指标，默认输出 `ducklake_ind`）/ `query-ind`（现算）/ `archive-month`（月归档）/ `lake-maintain`（**lake 生命周期维护**：过期旧快照 + 清理无引用数据文件）/ `status`（全链路新鲜度聚合）/ `backup`（整仓快照：`snapshot\|list\|prune\|verify\|restore\|anchor\|auto\|hook`）/ `mirror`（**已退役**，子命令暂留）——全部支持 `--json`（envelope schema=1）+ 退出码 0/1/2/3，契约见 `.agents\docs\CLI接口规范.md` |
| 应用 | `apps\sim_train\` | 交易模拟训练（CLI+终端控制台+Web 控制台 serve+操作台账 journal/watch+监督器 supervise.py）：逐日/分钟回放、同行情重练、指标形态训练；行情读业务层 lake（config.py `connect_v2()`）、指标读 `ducklake_ind\`（env SIM_TRAIN_DB_IND 可覆盖指定库；指 `*.duckdb` 走旧单体形态——**该文件已于 2026-09-29 删除，须先从快照恢复出旧库**；`mirror\` 镜像已退役，MVCC 下常驻只读不再阻塞写入方）|
| 应用（策略层） | `apps\strategy\`（2026-11-11 起随主仓 track）+ `apps\strategy_rs\` | 策略层：Python 运行器（loader/ctx/runner + manage 两遍管线 + 回测产物 reports + 股票池 universe）+ Rust 撮合引擎/股票池 CLI（binary `strategy`，workspace 第四成员）；策略样例 `apps\strategy\examples\{ashare,crypto}\`（**分域**：A 股 / 加密，loader 强制校验），产物区 `报告\回测\`；数据源正本 **lake 直连双视图**（`pl["bars"]="lake"`，业务层现场装配：`open/high/low/close`=后复权做信号、`raw_*`=原始价做撮合/涨跌停/资金，无 `f_end` 缩放；`"lake2"` 为等价历史别名；`fin_sql` 财务 PIT 口径正本不变），**除权除息会计层默认开启**（`D:\A-data\fact\xdxr\`；`--no-xdxr` 关闭），分钟级用 `bars_intraday="lake[:5min\|15min\|30min]"`（2009-01-05 起）；`bars="kline"` 与快照两件套均已退役；测试总入口 `tests\run_all.py`（**22 套件**，退出码可作门禁）；`python -m strategy …` 一律**须在 `E:\A-data\apps` 下运行**（否则 `No module named strategy`）|
| 应用（实盘信号台） | `apps\live\`（2026-11-11 起随主仓 track） | **A 股实盘信号台**（2026-10-09 立项）：盘后跑（数据 17:30 入库后）产操作单 —— 候选清单 + 持仓退出建议（**跑策略自己的 `manage()`**，与回测同源）+ 组合风控读数 + T+1 复盘（纸面执行：次一交易日开盘买入 → d1/d5/d20/MFE/MAE，样本不足=灰灯）；**信号=建议、持仓=事实、不自动下单**；`python -m live init/buy/sell/cash/positions/run/report/eval/logs/doctor`（须在 `E:\A-data\apps` 下跑；`--json` schema=1、退出码 0/1/2/3）；台账 `data\live.duckdb`（成交=事实、持仓=派生；超卖/重复录入当场拒）、报告 `data\reports\<账户>\<日期>\操作单.md`；测试 `tests\run_all.py [--full]`（含**独立 SQL oracle 对拍**：live 候选 == 源表复算）；设计正本 `.agents\docs\实盘系统设计.md` |
| 应用（全清单 · 12 个） | `apps\`（详见 [apps/README.md](apps/README.md)） | `sim_train\` 交易模拟训练（Python，回退实现）· `sim_train_rs\` 模拟训练 Rust 侧 · `strategy\` 策略层 Python 运行器 · `strategy_rs\` 策略层 Rust 撮合/股票池 CLI · `live\` A 股实盘信号台 · `live_crypto\` 加密实盘 · `live_core\` 实盘容器共用原语 · `dsh_data_daily\` 数据日更载体（插件）· `dsh_modes_preset\` 三模式预设正本 · `dsh_adata_console\` A-data 仪表台 · `dsh_chart_board\` K 线看板 · `research_lab\` 研究工场 |

Rust 引擎源码改动后：`%PY% scripts\md_tools\build.py build --release`（增量 6.6 秒 / no-op 0.6 秒）。

## 5. 已知坑（务必阅读）

1. **parquet 扫描规则**：事实层按 **月目录/日文件显式列表**扫描（归档月用 `data.parquet`）；
   确需 glob 时用 `*.parquet` 并排除名字含 `.tmp` 的半成品。⚠️ 历史文案写的 `?????????.parquet`
   （9 个 `?`）与实际命名脱节 —— 事实层是 `D:\A-data\fact\1min\<YYYY-MM>\<YYYY-MM-DD>.parquet`，
   照字面 glob 会**扫不到任何文件**（静默漏数据）；2026-10-01 全项目 review 更正。
2. **写入互斥**：lake 注册项 **11 条**（在役 **10 个** = biz/fin/idx/pools/ind/crypto/ann/rep/fut/tradfi（`tradfi` 2026-12-05 新增）；**`bt` 目录已于 2026-09-29 退役删除**，注册项暂留）
   MVCC 并发，读者可在写入期间查询；
   但**同一 catalog 是 SQLite WAL 单写者**——两个写入方勿并发。只有 `ADATA_DB_MODE=legacy`
   回落旧单体 `.duckdb` 时才有「写时独占 / 常驻只读挡写方」。
3. **判断缺口必须带条件**：停牌股返回零成交占位 K 线 → 判据是「上限之后是否存在 `vol>0` 的交易日」；
   上限一致也可能有整日空壳（须查 `null_count`）。
4. **重拉已入库日不会被 build-biz 重导**（`import_log` 幂等跳过）→ 修复配方
   `build-biz --date YYYYMMDD --force`（详见 AGENTS.md 已知陷阱）。
5. **腾讯分钟源**：深度 800 根（≈3.3 交易日）；`vol` 手×100=股；无 amount（`vol×close` 估算）；不覆盖北交所。
6. **lake 写入方勿并发**：同一 catalog.db 是 SQLite WAL 单写者——`build-biz` 与 `派生频率落地` 勿同时跑；
   `strategy pool refresh` 与池库维护同理（2026-09-29 lake 化后独立库互斥已解除）。
7. **DuckLake 无约束/无去重语义**：不支持 PRIMARY KEY/UNIQUE/CHECK/SEQUENCE；
   `INSERT OR IGNORE`/`OR REPLACE` **静默退化为普通 INSERT** —— 唯一性一律上移应用层（NOT EXISTS 守卫、序号 MAX+1）。

## 6. 数据质量与验证记录

- **v1 退役（2026-09-22）**：退役前实测五频率每日根数精确一致（241/48/16/8/4）、行数守恒，
  聚合数值与 DuckDB 独立重算及 tushare 外部真值全部一致；3 次整机硬断电期间原子落盘零损坏。
  数据曾全量备份至 `E:\A-data_backup\v1_退役_20260922\`（5841 文件 / 3,529,767,283 行 / 抽样哈希 20-20 一致；**该目录 2026-10-30 实测已整棵删除，此条为历史记录**）
- **v2 质检体系**：T1 结构 / T2 全量对账 / T3 质量抽查 / T4 因子 / T5 业务层 / T6 指标库 / T7 指数库 / T8 缺口归因 / T9 口径回归 / T10 统计异常；
  差额 546,695 行三桶完全对平（NULL 价占位 3,133 + 无因子 543,455 + 坏值过滤 107，2026-09-28 实测）
- **指标口径**：ewm 严格对齐 pandas 默认（adjust=False + ignore_na=False）；增量以 900 根预热接力，
  与全量重算差 ≤1e-9（oracle 互验见 `工作区\指标库_20260919\01_指标互验.py`）
- 建设过程存档：`G:\CHESHI\工作区\分钟库建设\`（历史，只读；`D:\CHESHI\` 同名目录 2026-10-30 实测已不存在）；v1 退役备份 `E:\A-data_backup\v1_退役_20260922\`（**2026-10-30 实测已整棵删除**）

## License

MIT — see [LICENSE](LICENSE).
