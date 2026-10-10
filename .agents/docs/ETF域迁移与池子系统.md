# ETF 域：CHESHI 迁移与 ETF 池子系统（2026-10-10）

> 来源：用户要求把 `D:\CHESHI` 的 **ETF 轮动策略 + 对应数据库**迁到本仓，且**策略不许硬编码池**、
> **数据要支撑一个较为完整的 ETF 池**。本文件 = 数据口径 + 日更链 + 池子系统 + 调参入口 + 已知缺陷 + 未完成项。
> 过程留痕（逐项实测数字）：`工作区\ETF轮动迁移_20261010\`（迁移记录 / ETF池报告 / 各验证脚本）。

## 1. 数据：ETF 事实层（全量 2,515 只，活水至最新交易日）

| 产物 | 内容 |
|:--|:--|
| `parquet_v2\etf\etf_day\<YYYY>.parquet`（12 个年文件） | **308,691 行（2026 年文件）/ 2,515 只 / 2015-01-05 ~ 2026-10-09** |
| `parquet_v2\etf\etf_basic.parquet` | 2,695 只名录（ts_code/name/fund_type/management/issue_date/track_index） |
| `parquet_v2\etf\etf_holdings.parquet` | 390,130 行季度持仓（2023Q1~2025Q4） |

列契约（16 列）：`ts_code, trade_date, open/high/low/close_raw, adj_factor, open/high/low/close_adj, vol, amount, pct_chg, trade_status, amount_unit`

### 口径（写死）

1. **代码**：`symbol`(6 位) → `ts_code`：`5` 开头 = `.SH`、`1` 开头 = `.SZ`（实测全库只有这两类；不匹配即报错不静默）。
2. **双视图**：`*_raw` = 市场原始价（与 CHESHI 主库 `etf_daily.close` 逐位相等，实测 10,625/10,625 行）；`*_adj` = `raw × adj_factor`（CHESHI 记作 qfq；比例意义上与后复权等价）。
3. 🔴 **单位归一（迁移时发现并修掉的源缺陷）**：`amount/(close×volume)` 全历史 ≈0.1、而 2026-09-17 那批 ≈100 ⇒ 同表尾部换了单位。反推 volume=手、历史 amount=千元、09-17 批=元；归一后对齐本仓 `biz.day_adj` 约定（**vol=股 / amount=元**），恒等式 `amount ≈ close×vol` 中位差 0.3%（超 25% 仅 205 行）。
4. 🔴 **源尾行被修正**：CHESHI 那批 2026-09-17 的行与权威源不符（159928 收 0.648 vs 腾讯 0.649、512480 1.005 vs 1.001，且 510880 缺该日）。日更脚本**覆盖写**已修正 223 行，`amount_unit='tx_bfq'` 标出溯源。

## 2. ETF 日更（`scripts\v2\落地\ETF日更.py`）

- **源 = 腾讯 fqkline**（`proxy.finance.qq.com\ifzqgtimg\appstock\app\fqkline\get`，`param=<sh|sz><code>,day,<起>,<止>,<根数>,bfq`，**必须 `trust_env=False`**）；tushare token 已失效、东财直连被拒（实测），故本仓 ETF 日线走腾讯。
- **行序 `[日, 开, 收, 高, 低, 量手]`**（O/C/H/L，非 OHLC，别抄错）；`vol×100` = 股；**腾讯日线无成交额** ⇒ `amount = close_raw × vol`（本仓已迁数据 `amount/(close×vol)` 中位 **0.9990** ⇒ 同口径估算；分钟日更 `分钟腾讯日更.py` 也是这条口径）。
- 与已迁数据**重叠日对拍**（2026-09-10~09-16，3 只票）：**价格逐位一致、量比 1.0000** ⇒ 源与单位确认。
- 覆盖写：同 `(ts_code, trade_date)` 以本次拉取为准（用于修源侧坏尾行）；原子落盘 `.tmp → os.replace`；写后 `notify_backup()`。
- 实测（2026-10-10 首跑）：**2,695 只 / 0 失败 / 新增 31,231 行 / 覆盖 223 行 / 约 9 分钟**（`--workers 8 --pause 0.2`）。
- 用法：`python scripts\v2\落地\ETF日更.py --days 30`（或 `--since` / `--codes` / `--dry-run` / `--json`）。

### 已知缺陷（消费方必须知道）

1. ⚠️ **尚未挂进「日更十步」与 DSH 定时任务** —— 目前需手动执行；补挂时同时更新 `data-cli\references\日更十步.md` 与任务提示（未做，见 §5）。
2. `trade_status` **恒为 1** ⇒ 停牌/无成交**无法识别**（只能靠缺行推断）。腾讯日线对**停牌日不返回行**，故"缺行"即停牌/无行情，判据要按缺行处理而不是按 0 成交。
3. **存活偏差**：库内 2,515 只 vs 名录 2,695 只（退市/清盘缺）；迁移期数据源已含有退市者则不受影响，无法保证。
4. 含 混合型/债券型/货币型 ⇒ 池筛选须显式过滤（本仓池按 `fund_type` 过滤）。
5. `adj_factor` 是**分段常数**（除权日跳变）——复权可用，勿当连续因子；日更**沿用最后一个已知因子**，若某标的期间除权，需人工核对（脚本未自动更新因子）。

## 3. 池子系统（三个规则池，真时点）

| 池 | 区间条数 | as-of 2026-10-10 成员 | 覆盖 | 口径 |
|:--|--:|--:|:--|:--|
| `etf_all` | 2,515 | 2,515 | 2015-01-05 → 开口 | 上市首日 → 开口（全体） |
| `etf_liquid` | 21,106 | 588 | 2017-02-01 → **2026-10-31** | 股票型 + 近 120 日**滚动**中位额 ≥1000 万 + 上市 ≥2 年 |
| `etf_industry` | 4,135 | 60 | 2017-02-01 → **2026-10-31** | 继承 liquid → 名称关键词归类 → **同指数去重** → **每类流动性前 N**（N=2） |

- **真时点语义**：每月**末**用「只用当时及以前数据」的 120 日滚动中位额做快照 → **次月 1 日生效、当月末止** ⇒ 成员集随日期真变化（实测 liquid 311@2024-06 → 588@now；industry 54 → 60），`pit=true`，可配 `universe_mode="daily"`。
- **规则 SQL 的坑**（都实测踩过）：
  ① **必须字面以 `SELECT` 开头**（Rust 剥掉 `--` 注释行后校验 `starts_with("select")` ⇒ `WITH ... SELECT` 被拒，改用子查询）；
  ② **`pit` 由 `refresh` 按列数自动置位**：返回 1 列 = 全区间 `pit=false`；返回 3 列（`ts_code, valid_from, valid_to`）= 真区间 `pit=true`；
  ③ **池库体检硬判据：`kind=rule` 必须 `pit=true`**（否则 rc=1）——这是本轮返工的直接原因；
  ④ `create` 不支持 `--replace`（换规则要 `drop --yes` 再 `create`）；
  ⑤ 池可引用池（读成员用裸 `pool_members`）；引用业务库用 `biz.`。
- **参数外置**（`元数据\etf_pools\`，改完 refresh 即生效，不动 SQL/策略）：`池标准.csv`（类型/均额/年限/每类只数）、`排除关键词.csv`（海外/商品/债券货币；**宽基不靠关键词排除——归不了行业的自然落选**）、`行业关键词.csv`（122 行，含优先级）、`pool_etf_{all,liquid,industry}.sql`。
- **刷新顺序**：先 `etf_liquid` 后 `etf_industry`，最后可跑 `池库体检.py --out .agents\skills\pool-cli\references\池资产台账.md`（台账是池资产人读正本，改了池不更新台账会被判红）。
- **池报告**：`工作区\ETF轮动迁移_20261010\ETF池报告_20261010.md`（漏斗/行业归属/旧 21 逐只诊断/流动性 TOP20/调参指引）。
- 与旧 21 只（CHESHI 硬编码）：21/21 进 `etf_liquid`、17/21 进 `etf_industry`；未进的 4 只 = 2 只港股类（按设计排除海外）+ 2 只被同类前 2 挤出。

## 4. ⚠️ CHESHI 侧口径提醒

`.agents\skills\etf-rotation\SKILL.md` 头版 `+158.19%` / Sharpe 0.64 **已被策略文件自己勘误作废**（未复权价 + 当日收盘成交 + 零费用）；
现行口径（V9 引擎：次日开盘 + 滑点千 1 + 佣金万 2.5、adj_nav 复权、2022-09-16~2026-09-17）= **带 MA30 闸门 +9.41%（年化 +2.36% / MDD −23.4% / Sharpe 0.23）**，无闸门 **−36.63%**。迁移验收以策略文件口径为准。

## 5. 未完成

| # | 事项 | 说明 |
|:--|:--|:--|
| 1 | **策略移植** | `etf_rotation_final.py` → 本仓契约（`CONFIG.universe=["pool:etf_industry"]`，不硬编码）+ `apps\strategy\sources.py` 新增 ETF 数据源（`bars="etf"`）→ 回测对拍 CHESHI 现行口径 |
| 2 | **ETF 日更入链** | 脚本已可用但未挂「日更十步」①步序 ②DSH 定时任务 ③落地回归；补挂时同步 `日更十步.md` 与 `日更自动化体检.py` 的检查清单 |
| 3 | **实盘接入** | 周频调仓 + MA5 日止损适配 `manage()` ⇒ `apps\live` 的 `etf_rot` 账本 |
| 4 | 复权因子日更 | 日更只带价量；ETF 分红/折算需更新 `adj_factor`（现靠沿用最后值，除权会发生跳变） |
