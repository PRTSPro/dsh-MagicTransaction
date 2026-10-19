---
name: 'ann-cli'
description: 'A-data 公告域(E:\A-data，ducklake_ann)驱动手册。本技能应在用户要求"查公告/查某天的公告/查某只票的公告/公告原文/公告正文"、"公告库更新了吗/公告日更/回补公告"、"业绩预告公告/定期报告披露日/招股书"、"公告 markdown/ann_md"，或提到 ducklake_ann、ann_master、公告日更.py、公告事件派生.py、公告质检.py、ann_forecast/ann_express/ann_disclosure、md_tools status 的 ann 节时使用。行情与日更走 data-cli；财务 PIT 事件表走 data-cli 的财务节；加密走 crypto-cli。'
whenToUse: '当用户说「最近有什么公告/某天发了什么公告/某只票的公告/公告原文在哪/公告正文能读吗/公告库更了吗/帮我补某天的公告/业绩预告公告」等，或 Agent 要读写 ducklake_ann（第 7 个在役 lake，key=ann）、跑 scripts\v2\落地\公告日更.py 与 公告事件派生.py、读 E:\A-data\ann_md\ 下的 markdown、或解释 fin 库 ann_* 三表来源时。⚠️ 公告事件表是 **ann_master 的投影**，手改 fin.ann_* 会在下次派生时被覆盖。'
---

# A-data 公告域驱动手册

> 事实源唯一化：**全量公告只写 `ducklake_ann.ann_master`**（`公告日更.py`）；
> `ducklake_fin.ann_forecast/ann_express/ann_disclosure` 是它的**规则投影**（`公告事件派生.py`），
> 供旧下游（财务质检/公告PDF归档）继续按原列契约消费。
> **口径正本** → `.agents\docs\公告域.md`（表结构 / 投影契约 / A1~A7 / 翻页与日期口径）；
> 实施记录（存档，非正本）→ `工作区\公告库建设_20261005\设计方案_公告库_20261005.md`（迁移差异台账 / 翻页 bug 复盘 / 验收矩阵）。
> 源协议细节 → `free-source-data` 技能 `references\巨潮公告流.md`；日更位置 → `data-cli` 的 `references\日更十步.md` ⑧ 步。

## 0. 铁律（违反必翻车）

1. **`ann_date` = 源分组日，不是时间戳日**。同一 `seDate` 查询会返回上传时刻落在**次日 00:0x** 的公告
   （实测 2026-09-30 有 245 条）⇒ 入库按请求日、时间戳日另存 `pub_date`。**按日聚合一律用 `ann_date`**；
   若按时间戳算日期，窗口 DELETE 会删不干净且天天假报 partial。
2. **翻页按「本页是否满 30」停，不信 `totalpages`**（源会少报：实测声明 505 条只给 16 页，
   而第 17 页真有 25 条 ⇒ 按它停**每天都丢尾部** 10~100 条）。越界页返回 `total=0`，
   故"当日总量"取各页最大值。判据：`ann_import_log.n_rows == src_total`（容差 0.2%）。
3. **`pageSize` 硬固定 30/页**；限流敏感（2.5s 间隔稳、1.1s 连发 ~6 次即 504），
   被限流时会「TCP 已建立但一个字节都不回」——脚本有 90s 硬超时看门狗 + 会话重建。
   **拉取期间不要并发打同一源**（会把正在跑的回填一起拖慢）。
4. **写 DuckLake 禁用 `executemany`**（4320 行 157 秒且可能静默不落库）⇒ 一律
   `register(df)` + `INSERT ... SELECT`，且**写后读回核对**。唯一键靠应用层（无 PK/UNIQUE）。
5. **不要手改 `fin.ann_*`**：它是投影，下一次 `公告事件派生.py` 会整窗覆盖。
   要改数据 → 改 `ann_master`（或改 `公告规则.py` 的口径后重跑派生）。
6. **两个标题口径是故意的**：`ann_master` 存**裸标题**（事实层）；投影**补回「公司名：」前缀**
   （旧全文检索格式，实测 1,186/1,188 成立）。看到两处标题不同不要"修"。
7. **退出码是成败判据**（0/1/2/3）；**禁止 `| tail` 收尾**（吞退出码）。

## 1. 机器接口（全部 `--json` → envelope schema=1 走 stdout）

```bash
%PY% = E:\A-data\.venv\Scripts\python.exe
$MD  = E:\A-data\scripts\md_tools\target\release\md_tools.exe
```

| 命令 | 作用 | 关键字段 |
|:--|:--|:--|
| `%PY% scripts\v2\落地\公告日更.py` | 日更（上次成功日-1 ~ 今天；幂等） | `window,days,total_rows,abnormal,md{done,failed,backlog},results[]` |
| 同上 `--起 D1 --止 D2` | 回填/补窗口（**可断点续跑**） | 同上；`results[].status ∈ ok/partial/fail` |
| 同上 `--md-limit N` | 顺带抽正文 markdown（默认 300/次） | `md.done/failed/backlog` |
| 同上 `--md-scope all\|key\|none` | 正文范围（默认 key）；`none` = 只重建索引 | — |
| 同上 **`--只做md`** | **不拉源、只补正文**（补 md 必用它；否则会先把整窗元数据重拉一遍） | `md.done/failed/gone/backlog` |
| 同上 `--只索引` | 只重建当日 `_index.md`（不下载；**索引按库内真实状态重建**） | 同 `--md-scope none` |
| 同上 `--补漏` | 只重拉账本里 `partial/fail` 的日子（**忽略 `--起/--止`**，日志会明说） | `results[]` |
| 同上 `--间隔 S` | 页间节流（值域 **[0.5, 60]**，回填建议 1.5~3.5） | 超范围即 `bad_args` rc=2 |
| `%PY% scripts\v2\落地\公告事件派生.py [--起 --止] [--验证]` | ann_master → fin 三表投影 | `events{ann_forecast,ann_express,ann_disclosure}`；**未覆盖窗口 rc=1 拒绝**（`--允许缺日` 才强行） |
| `%PY% scripts\v2\质检\公告质检.py` | A1~A7 域质检（离线秒级） | `verdict,checks[],failed,warned` |
| `$MD status` | 全链路面板；**`ann` 节只报不判**（节序号见 `--json` 的 `sections[]` 顺序，人读视图不编号） | `sections[]` 里 name=ann |

## 2. 数据与文件布局

| 对象 | 位置 | 说明 |
|:--|:--|:--|
| `ann_master` | `ducklake_ann` | 1 行 = 1 条公告；唯一键 `ann_id`（= PDF 文件名数字）；列含 `ts_code/sec_name/ann_date/ann_time/pub_date/ann_ts_ms/title/pdf_url/column_id/ann_type/…` |
| `ann_import_log` | 同上 | 逐日账本 + 完整性门（`src_total` vs `n_rows`、`status`） |
| `ann_md_index` | 同上 | 正文索引（`md_path/md_bytes/sha256/engine/status`） |
| 正文 markdown | `E:\A-data\ann_md\<YYYY>\<YYYY-MM-DD>\<ann_id>.md` | **持久层**（PDF 按季清理）；目录说明见 `ann_md\README.md` |
| 当日索引 | `…\<YYYY-MM-DD>\_index.md` | **读一天公告从这里进**（含未抽正文的条目） |
| PDF（临时） | `E:\A-data\ann_pdf\<日期>\<id>.PDF` | 由 `公告PDF归档.py` 管，按季 `--清理`；索引在 `ducklake_fin.ann_pdf_files` |

## 3. 常见任务配方

```bash
# 日更（⑧c 步；正常交易日 3~9 分钟）
%PY% scripts\v2\落地\公告日更.py

# 回填/补一段（幂等、可断点续跑；8 月高峰约 9 分钟/天）
%PY% scripts\v2\落地\公告日更.py --起 20260715 --止 20261002 --md-scope none

# 补正文 markdown（key 范围；抽查用 --md-limit 20）
%PY% scripts\v2\落地\公告日更.py --起 20260901 --止 20260930 --md-limit 800

# 派生（⑧d 步）：事件表落后于 fin 时跑；未覆盖窗口会被拒
%PY% scripts\v2\落地\公告事件派生.py --起 20260715 --止 20261002

# 查一天（先读索引，再读单条正文）
notepad E:\A-data\ann_md\2026\2026-09-30\_index.md

# 查某只票 / 关键词（只读 SQL）
%PY% -c "import sys;sys.path.insert(0,r'E:\A-data\scripts\v2');import duckdb;from lakedb import lake_attach;con=duckdb.connect();lake_attach(con,'ann',ro=True,use=True);print(con.execute(\"select ann_date,title,pdf_url from ann_master where ts_code='600519.SH' order by ann_date desc limit 20\").fetchall())"
```

## 4. 判读（`公告质检.py`）

| 判据 | 含义 | 红了怎么办 |
|:--|:--|:--|
| A1/A2 | 三表齐备非空 / `ann_id` 全表唯一 | 重跑对应窗口 |
| A3 | 逐日账本（ok 比例；**基准=库内最新公告日**，不按今天 ⇒ 假期不误报） | 重跑 `ann_import_log` 里 partial/fail 的那几天 |
| A4 | 索引称 ok 的文件必须存在且非空 + front-matter 合法 | 重跑 `--md-limit` 会重试 failed |
| A5 | fin 三表 vs ann_master 重放投影**逐行一致**（只判已覆盖日） | 跑 `公告事件派生.py` |
| A6 | 与 `tsh_forecast/express` 冻结基线对账（提示级） | 基线只到 2026-09，低命中属口径期差 |
| A7/A7b | 注册表三处同构（`lakedb.py`/`main.rs`/`backup.rs`）+ 二进制认 ann | 补漏处并 `build.py build --release` |

## 5. 陷阱速查

| 症状 | 根因 | 解 |
|:--|:--|:--|
| 某天 n_rows < src_total ／ 抓一天几十分钟还没完 | 翻页两个历史 bug（**均已修**）：信 `totalpages` 会少拉尾部；上限写成随页增长的量 ⇒ 永不触发 + 越界页整页重复 ⇒ 白翻几千页 | 升级脚本并重跑该窗口（回归 C-1i）；撞 100 页上限时日志会明说"缺 ≈N 条" |
| 卡住十几分钟无输出 ／ `partial` 每天有一点 | 前者=源"接受连接不回包"；后者=源列表在取数期间抖动（撤回/更正） | 前者等 90s 看门狗（自动重建会话）、别并发打源；后者容差 0.2% 内属正常 |
| 只有 4 家预告 ／ 投影缺某条"…第二季度报告" | 巨潮大量预告藏在**招股说明书/半年报**里（标题不含"业绩预告"）；基金/ETF 定期报告被**有意排除**（该表只收个股） | 要全量预告名单走东财 `RPT_PUBLIC_OP_NEWPREDICT`；定期报告直接查 `ann_master` |
| md 正文空白、索引里是 `[扫描件]` | 该 PDF **无文本层**（扫描件；实测有 47.8MB/150 页、37.5MB 整本扫描的半年报，**两个引擎都抽 0 字**） | `status='empty'` 是**如实标注**；补正文需 OCR 通道（不是重试——重下同一份还是空的） |
| `Expecting value: line 1 column 1` | 源返回 **HTTP 504 的 HTML 页**（网关过载），非解析 bug；峰值日深层页高发 | 页级容错已内置（缺页跳过、>8 页才判失败）；**调大 `--间隔`（回填 3.5s）并冷却**，别靠频繁重试 |
| 整天没日志、像是挂了 | 成功的页**不写日志**；0821 有 315+ 页、跑完要 13~20 分钟 | 先看 `AD_ANN_DEBUG=1` 的 `delta` 是否在动，**别急着 kill**（重启还会撞源限流） |
| 账本里有 partial/fail 想重拉 | `last_success` 只前进 ⇒ 日更窗口覆盖不到回填期的漏日 | 跑 **`--补漏`**（读账本挑出 partial/fail 重拉，幂等） |
| 某天"源 X / 入库 Y"差几百条且判 partial | 接口**单查询最多 100 页/3000 条**（第 101 页起整页重复）；已按 `plate`(sz/sh/bj) 分流，但**单个分区**仍可能 >3000（实测 0825 的 sz 3,357） | 属**源侧深度上限**，拿不到的那部分由完整性门如实记录（不掩盖）；别再试 `column`/排序/`category`——实测均无效 |
| 抓一天跑了几十分钟还没完（撞源侧上限） | 越界页整页重复 + 页数上限写错（**已修**）会白翻到几千页 | 回归 C-1i：整页重复即停、上限由**首页**声明推出 |
| 改派生窗口后担心丢列 | `ann_forecast` 是 **13 列**（契约 8 + 5 个早期解析实验列）；窗口重写 DELETE+INSERT ⇒ **非契约列被刷 NULL 且无判据报警** | 已修：`merge()` 搬运非契约列（回归 C-1j）；查同类用 `catalog.db` 的 `ducklake_snapshot` + `表 AT (VERSION => N)` |
| 备份里没有公告库 | `backup.rs::LAKE_DIRS` 漏 ann（A7 专抓这个） | 补上并重编 |

## 6. 边界（本域不做）

- **不做**公告全文检索（markdown 已有，检索靠 `title LIKE` 或外部工具）；
- **不做**预告数值结构化（区间金额走东财接口/PDF 解析，另行立项）；
- **不改**`tsh_*` 冻结基线的历史地位（它管 2026-09 以前）；**不碰**加密域与策略层（无依赖）。
