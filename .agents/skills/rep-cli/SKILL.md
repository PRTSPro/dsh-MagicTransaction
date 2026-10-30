---
name: rep-cli
description: 'A-data 研报域(E:\A-data，ducklake_rep)驱动手册：当天全市场研报的拉取、PDF→Markdown 存档、结构化汇总与质检。Use when 用户要求"拉今天的研报/更新研报库/研报日更"、"查研报/查某天的研报/某只票的研报/某机构研报/行业研报"、"研报正文/markdown 存档在哪"、"研报汇总/今天有什么研报/评级变动/目标价/EPS 预测调整/主题热度"、"研报库状态/研报质检不过"，或提到 ducklake_rep、rep_master、rep_md、rep_sum、研报日更.py、研报汇总.py、研报质检.py、md_tools rep、东财 reportapi、infoCode 时使用。行情/日更主链走 data-cli；公告走 ann-cli；知识库(投研台)走 investment-desk。'
---

# 研报域（rep-cli）

**一句话**：东财研报中心按日**全市场**枚举 → 元数据进 `ducklake_rep`，正文 PDF 抽成 markdown 存 `rep_md\`，再算 5 张派生表 + 出 `rep_sum\<日期>.md`（读一天研报的入口）。独立成域，与 A 股行情/公告/财务解耦。
> **口径正本** → `.agents\docs\研报系统.md`（东财枚举口径 / PDF→markdown / 5 派生表 / R1~R8 判据 / 边界）；
> 源协议与公共规则 → `scripts\v2\研报规则.py`（落地与质检/汇总**共用一份**）。

## 铁律（先看这 7 条）

1. **rc 是成败判据**：0=ok / 1=partial·fail 或质检 FAIL / 2=bad_args。**别用 `| tail` 吞退出码**（用 `$LASTEXITCODE` 或 `--json`）。
2. **研报是"活"数据**：盘后持续发布。15:00 查当天只有个位数属正常（实测 2026-10-12 15:00 = 6 篇个股研报，全天 58 篇）⇒ **当天拉取请在盘后**；漏了用 `--补漏` 补最近 14 天非 ok 的日子。
3. **必须验 `%PDF` 魔数**：`pdf.dfcfw.com` 有 TencentEdgeOne 反爬，挑战页也返回 200/`application/pdf`（987 字节 script）。脚本已内置解 cookie 重试，别自己写"看状态码"的判据。
4. **写库只走落地脚本**：`研报日更.py` 是唯一写 `rep_master/rep_import_log/rep_md_index` 的入口；派生 5 表只由 `研报汇总.py` 重建（幂等 DELETE 当日 → INSERT）。查询一律只读挂载。
5. **真 PDF 是唯一正文源**：`rep_md` 是 PDF 文本层（非版面还原，表格退化为逐行文本），**不做 OCR**；扫描件走 `empty`。
6. **源字段类型不齐**：`author/researcher` 实测会返回 list；源 record **没有 `qType` 字段**（类别靠脚本注入的 `_qtype` + `column` 码细分）⇒ 判类别别按 title 猜。
7. **`ratingChange` 数值语义未解码**（实测取值 {0,2,3,4}，无官方文档）⇒ 评级方向只看 `ratingName` vs `lastRatingName` 档位（首次/上调/下调/维持），别用那个数字。

## 机器接口

统一入口等价（薄壳，参数透传）：`%PY% scripts\v2\adata.py land 研报日更` / `… land 研报汇总` / `… qc 研报质检`。

| 命令 | 用途 | 关键字段 |
|:--|:--|:--|
| `%PY% scripts\v2\落地\研报日更.py [--date D\|--start\|--end] [--补漏] [--json]` | 拉元数据 + PDF→markdown + 账本 | `days[].declared/stored/status`、`md.{ok,empty,fail,gone}` |
| `研报日更.py --init` / `--status` / `--verify` / `--self-test` | 建库 / 进度 / 账本对账 / 离线自检 | 同上 |
| `研报日更.py --no-md` / `--md-scope 个股\|none` / `--limit N` / `--force-md` / `--keep-pdf` / `--interval S` | 只回填元数据 / 裁范围 / 限篇数 / 重做正文 / 留 PDF 缓存 / 限速（默认 1.0s，**<0.2 即 bad_args**） | — |
| `%PY% scripts\v2\落地\研报汇总.py [--date D] [--window N] [--json]` | 派生 5 表 + `rep_sum` 日汇总 | `categories/orgs/industries/stocks/rating_changes/eps_revisions/themes/target_prices` |
| `研报汇总.py --verify --date D` / `--status` | 派生 vs 重算逐值对拍 / 派生覆盖 | — |
| `%PY% scripts\v2\质检\研报质检.py [--json] [--online --limit 3]` | R1~R8（离线秒级） | `verdict/checks/failed/notes` |
| `md_tools rep status\|query\|summary\|find` | Rust 面：状态 / 查 / 读汇总 / 关键词 | `md_tools rep --help` |
| `md_tools status` 的 `rep` 节 | 只报不判（研报按发布日推进，周末/假期本就 0 篇） | — |

## 数据与文件布局

- 库：`E:\A-data\ducklake_rep\`（`catalog.db` + `data\`；key/alias = `rep`）
- 事实表：`rep_master`（1 行 = 1 篇，唯一键 `rep_id` = 东财 `infoCode`，如 `AP202610121830353047`）/ `rep_import_log`（逐日账本：源声明 `hits` vs 实存、md 三态、请求数、耗时）/ `rep_md_index`（每篇 md 的路径/字节/页数/引擎/状态/指纹）
- 派生表：`rep_daily_stats` / `rep_stock_daily` / `rep_org_daily` / `rep_eps_revision`（同机构同标的 vs 上一次预测）/ `rep_theme_daily`（标题主题，词表 = `scripts\v2\研报规则.py::THEMES`）
- 正文：`E:\A-data\rep_md\<YYYY>\<YYYY-MM-DD>\<rep_id>.md`（**持久层**）+ 同日 `_index.md`（表格：类别/机构/代码/名称/评级/标题/链接）
- 汇总：`E:\A-data\rep_sum\<YYYY-MM-DD>.md` 与 `.json`（`--window N` → `<日期>_近N日.md`）
- 状态：`E:\A-data\_state\研报\研报日更_状态.json`；PDF 缓存：`_tmp\rep_pdf\<日期>\`（默认不留，`--keep-pdf` 才写）
- 类别枚举：`个股研报 / 行业研报 / 策略报告 / 宏观研究 / 券商晨会`（`column` 码：`002003001`/`002003002`=晨会、`002001001*`=宏观、`002001002*`=策略）

## 任务配方

- **拉今天**：`研报日更.py` → `研报汇总.py` → `研报质检.py`（三连，秒级~分钟级）。
- **补历史**：`研报日更.py --start D1 --end D2 --interval 1.0`（默认 1.0s/请求，别调小于 0.2）。
- **只回填元数据**（先看有多少、再决定下正文）：`--no-md`；正文后补 `--force-md`。
- **读一天**：先看 `rep_sum\<日期>.md`（概览/机构榜/行业热度/评级变动/EPS 调整/主题），需要原文再进 `rep_md\<年>\<日期>\_index.md` 点单篇。
- **单票/单机构**：`md_tools rep query --code 600176` / `--org 中银证券` / `--rating-dir 上调 --json`。
- **关键词**：`md_tools rep find --keyword 机器人`（标题/名称/机构/代码）。
- **日常自动化**：Windows 计划任务「A-data 研报机械」= `日更机械.py --phase research`，**22:40**（独立于 17:00 主链）；改步骤/路径要同步 `日更机械.py` 的 STEPS 与 `日更自动化体检.py` 的 `EXPECT_WIN_TASKS`。

## 判读表（红了怎么办；**已挂门禁「研报域质检」域**，判据定义 → `.agents\docs\研报系统.md` §4）

| 症状 | 判据/根因 | 处置 |
|:--|:--|:--|
| 当天篇数少（<10） | 盘中跑（研报盘后才发） | 盘后重跑，或 `--补漏` |
| `partial` | 源声明 > 实存（活数据/限流） | 原样重跑一次；仍 partial 看 `rep_import_log.note` |
| `md fail` | PDF 取数失败（CDN 抖动/挑战） | `--force-md` 重跑该日；仍失败看 R8 `--online` 明细 |
| `md empty` | PDF 无文本层（扫描件） | 正常记 `empty`（需 OCR 才补全，v1 不做） |
| `gone` | 源侧 404/410 | 不重试（源已删/替换），保留元数据 |
| 质检 R2 红 | 账本 vs 实存不符 | 重跑该日落地；仍不符查是否两个写方并发 |
| 质检 R3 红 | md 缺文件/字节数不符/索引链接数 != 磁盘 | 跑 `--force-md` 重建该日；索引按库内状态重建 |
| 质检 R5 红 | 派生是旧的（落地成功但没跑汇总） | `研报汇总.py --date D` |
| 质检 R7 红 | 注册表漏 `rep`（常见：`backup.rs::LAKE_DIRS`） | 三处补齐：`lakedb.py` / `main.rs::LAKES` / `backup.rs::LAKE_DIRS` |

## 陷阱速查

| 症状 | 根因 | 解 |
|:--|:--|:--|
| PDF 存成 987 字节 | EdgeOne 挑战页（Content-Type 骗人） | 验 `%PDF`；`研报规则.edgeone_cookies()` 解 cookie 重试 |
| 类别全变「其他」 | 源 record **没有 `qType`**，只认注入的 `_qtype` | 用 `研报日更.py` 的注入路径，别手写解析 |
| front-matter 出现 `nan` | pandas 可空列读回 NaN，truthy 判定踩坑 | 渲染前过 `研报规则.clean_row()`（已内置） |
| 目录名像 `2026--1-0-09` | 日期同时支持 ISO/紧凑，拼路径前没归一 | 一律过 `研报规则.iso_day()` |
| 派生写库 BinderException | 代码列名 ≠ DDL 列名 | `研报汇总.py --self-test`（内存库比对列名，已内置） |

## 边界（写死）

- v1 **不接**：新股研报/机构调研栏目（不在本接口）、iwencai NL 检索（需 key）、OCR、版式表格还原、正文语义分析（LLM 摘要）。
- 目标价/EPS 覆盖率**天然低**（实测 137 篇里目标价 2 篇、今年 EPS 20 篇）—— 源侧字段常态，不是丢数据；**源侧当天没收的研报要不回来**（`源声明 vs 实存` 是唯一完整性判据）→ `.agents\docs\研报系统.md` §6。
- `ratingChange`/`encodeUrl` 等字段**原样存但不解释**（未解码的不许当口径用）。
- 研报是**他人叙事**：只有引用权，不构成买卖理由（引 `investment-desk` DEC-2）。
