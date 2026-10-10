# ETF 域：CHESHI 迁移与 ETF 池子系统（2026-10-10）

> 来源：用户要求把 `D:\CHESHI` 的 **ETF 轮动策略 + 对应数据库**迁到本仓，且**策略不许硬编码池**、
> **数据要支撑一个较为完整的 ETF 池**。本文件 = 数据迁移口径 + 池子系统设计 + 调参入口 + 已知缺陷 + 未完成项。
> 过程留痕（逐项实测数字）：`工作区\ETF轮动迁移_20261010\迁移记录_20261010.md`。

## 1. 数据：ETF 事实层已迁入（全量 2,514 只，不是只迁 21 只）

| 产物 | 内容 |
|:--|:--|
| `parquet_v2\etf\etf_day\<YYYY>.parquet`（12 个年文件） | **2,600,810 行 / 2,514 只 / 2015-01-05~2026-09-17** |
| `parquet_v2\etf\etf_basic.parquet` | 2,695 只名录（ts_code/name/fund_type/management/issue_date/track_index） |
| `parquet_v2\etf\etf_holdings.parquet` | 390,130 行季度持仓（2023Q1~2025Q4） |

列契约（16 列）：`ts_code, trade_date, open/high/low/close_raw, adj_factor, open/high/low/close_adj, vol, amount, pct_chg, trade_status, amount_unit`

### 口径（写死）

1. **代码**：`symbol`(6 位) → `ts_code`：`5` 开头 = `.SH`、`1` 开头 = `.SZ`（实测全库只有这两类；不匹配即报错不静默）。
2. **双视图**：`*_raw` = 市场原始价（与 CHESHI 主库 `etf_daily.close` 逐位相等，实测 10,625/10,625 行）；`*_adj` = `raw × adj_factor`（CHESHI 记作 qfq；比例意义上与后复权等价；复权自洽 2.2e-16）。
3. 🔴 **单位归一（源缺陷，必须做）**：`amount/(close×volume)` 全历史 ≈0.1、而 2026-09-17 那批 ≈100 ⇒ 同表尾部换了单位。反推 volume=手、历史 amount=千元、09-17 批=元；归一后对齐本仓 `biz.day_adj` 约定（vol=股 / amount=元），恒等式 `amount ≈ close×vol` 中位差 0.3%、P95 1.85%（超 25% 仅 205 行）。

### 已知缺陷（消费方必须知道）

1. **数据止于 2026-09-17** ⇒ 本仓**尚无 ETF 日更链**（实盘/回测前必须补）。
2. `trade_status` **恒为 1** ⇒ 停牌/无成交**无法识别**（只能靠缺行推断）。
3. 30 行 `amount` 置 NULL（单位无法判定）；来源记在 `amount_unit` 列。
4. **存活偏差**：库内 2,514 只 vs 名录 2,695 只（退市/清盘缺）。
5. 含 混合型 237 / 债券型 206 / 货币型 30 ⇒ 池筛选须显式过滤（本仓池已按 `fund_type` 过滤）。
6. `adj_factor` 是**分段常数**（除权日跳变）——复权可用，勿当连续因子做因子研究。

## 2. 池子系统（解决"策略不许硬编码"）

三个**规则池**在 `ducklake_pools`（改 CSV → `strategy pool refresh` 即生效，**不用改 SQL、不用改策略**）：

| 池 | 只数 | 口径 | 依赖 |
|:--|--:|:--|:--|
| `etf_all` | 2,514 | 全部有行情者 | — |
| `etf_liquid` | 597 | 股票型 + 近 120 日均额 ≥1000 万 + 上市 ≥2 年（不排除宽基/海外/商品） | — |
| `etf_industry` | 60 | 继承 liquid → 名称关键词归类 → **同指数去重** → **每类流动性前 N**（N=2） | **先刷 liquid** |

参数文件（`元数据\etf_pools\`）：`池标准.csv` / `排除关键词.csv` / `行业关键词.csv`（122 行，含优先级）/ `pool_etf_liquid.sql` / `pool_etf_industry.sql`。
池报告：`工作区\ETF轮动迁移_20261010\ETF池报告_20261010.md`（漏斗 / 行业归属 / 旧 21 逐只诊断 / 流动性 TOP20 / 调参指引）。

### 规则池 SQL 的坑（实测）

1. **必须字面以 `SELECT` 开头**：Rust 侧剥掉 `--` 注释行后校验 `starts_with("select")` ⇒ `WITH ... SELECT` 会被拒（改用子查询）。
2. 单条语句、首列 `ts_code`（可选 `valid_from/valid_to`）。
3. 池可**引用池**：读成员用裸 `pool_members`（`WHERE pool='etf_liquid'`）；引用业务库用 `biz.` 前缀。
4. `create` **不支持 `--replace`**：换规则要 `drop --yes` 再 `create`。

### 与旧 21 只（CHESHI 硬编码）的关系

21/21 进 `etf_liquid`、**17/21 进 `etf_industry`**；未进的 4 只 = 2 只港股类（按设计排除海外，改 `排除关键词.csv` 可保留）+ 2 只被同类前 2 挤出（调 `每类只数`）。

## 3. 未完成（下一步）

| # | 事项 | 说明 |
|:--|:--|:--|
| 1 | **策略移植** | `etf_rotation_final.py` → 本仓契约（`CONFIG.universe=["pool:etf_industry"]`，不硬编码）+ `apps\strategy\sources.py` 新增 ETF 数据源（`bars="etf"`）→ 回测对拍 CHESHI 现行口径 |
| 2 | **ETF 日更链** | 数据止于 2026-09-17；需落地脚本 + 水位守门 |
| 3 | **实盘接入** | 周频调仓 + MA5 日止损适配 `manage()` ⇒ `apps\live` 的 `etf_rot` 账本 |
| 4 | 时点语义（可选） | 现池 `pit=False`（全区间常量成员）；要"月度重选"需规则 SQL 输出真实 `valid_from/valid_to` |

## 4. ⚠️ CHESHI 侧口径提醒

`.agents\skills\etf-rotation\SKILL.md` 头版 `+158.19%` / Sharpe 0.64 **已被策略文件自己勘误作废**（未复权价 + 当日收盘成交 + 零费用）；
现行口径（次日开盘 + 滑点千 1 + 佣金万 2.5、adj_nav 复权、2022-09-16~2026-09-17）= **带 MA30 闸门 +9.41%（年化 +2.36% / MDD −23.4% / Sharpe 0.23）**，无闸门 **−36.63%**。迁移验收以策略文件口径为准。
