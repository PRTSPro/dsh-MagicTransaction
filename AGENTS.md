# AGENTS.md — A-data 分钟库 AI 协作指引

> 本文件供 AI Agent 在本数据库上工作时使用。**动任何东西之前先读完本文件。**
> 数据与脚本概览 → 同级 `README.md`（人读版）。
> 可复用技能库 → `.agent\skillsree-source-data\SKILL.md`（免费数据源工程实战手册：接入配方/校准方法论/陷阱表）

## 定位

A 股分钟级行情库：**v1 冻结层（1min × 5841 只 × 2009-01-05 ~ 2026-09-16，派生目录已移回收站待处置）
＋ v2 活层（后复权 1min、5/15/30min 物化 + 60min 视图，活水至最新交易日）**，
Parquet 落地 + DuckDB 视图入口。本目录（`F:\A-data`）自包含：数据/脚本/元数据/文档。

## 硬约束（违反会出错或损坏数据）

1. **查询一律 `read_only=True` 打开 duckdb**：
   `duckdb.connect(r'F:\A-data\minute.duckdb', read_only=True)`
2. **glob 禁用 `*.parquet`**：写盘临时文件可能被匹配（IO Error 或读到半成品）。
   用 `?????????.parquet`，或 `*.parquet` + 过滤文件名含 `.tmp.` 的。
3. **禁止直接写 `parquet\` 目录**：写入必须走脚本（原子落盘 `.tmp` → `os.replace`）。
   自造写入绕过原子性，断电时会损坏数据。
4. **`stk_mins` 单次上限 8000 行，超限静默截断不报错** → 任何拉取必须按 ≤31 交易日分段。
5. **失败标的不自动重试**（失败码写进 `progress.json` 的 `done`）→ 重试前先从 `done` 移除该代码。
6. **两套 tushare token 不通用**：本库 = 代理 `t.xiaodefa.top` + 拉取器内硬编码 token；
   `quant_db` 主库 = 官方 `api.tushare.pro` + `.env` token。别混用，验证前先读脚本头部确认。
7. **Python 解释器必须 `D:\CHESHI\.venv\Scripts\python.exe`**（系统 python 无 duckdb/tushare）。
8. **并发上限 8**（16/24 无收益，32 触发限流）；拉取运行时禁止另开并发测速（连接数硬上限，
   超限表现为快速拒绝而非变慢）。
9. **改完 v2 事实层 1min 数据必须重跑下游**：`build-biz`（复权入库）→ `派生频率落地`
   （5/15/30min+日K 物化、60min 视图）→ `build-ind`（指标），不会自动更新；
   v1（`parquet\1min`）已冻结，不再聚合。

## 技术栈与分层约束（2026-09-19 定稿）

> **正式技术栈 = Rust；Python 只负责拉取、测试、临时。** 判据一句话：
> **这段逻辑要长期重复运行吗？** 是 → Rust（`scripts\md_tools\`）；
> 否 → Python（拉取 / 质检 / 工作区）。两侧结果必须可互验。

### 一、Rust —— 正式计算引擎（唯一正式计算资产）

- 位置：`scripts\md_tools\`，单二进制制品模式：编译一次反复运行，日更运维**永不触发编译**
- 职责：一切长期重复运行的计算与写入——复权入库（`build-biz`）、指标计算（`build-ind`），
  以及后续新增的派生/聚合/导出类正式计算
- 新计算需求一律以子命令形式加入，照抄 `build-biz` 模式
  （全量/日更/对账三模式 + import_log 幂等 + 事务原子落库）
- 编译：增量 release 实测 **~11 秒**；冷编译（bundled duckdb 首次拉起）只发生一次，
  `target\` 常驻**不清理**；bash 中 cargo 不在 PATH，构建一律走 `build.py` 包装

### 二、Python —— 拉取 / 测试 / 临时（越界即违例）

只允许四类：
1. **拉取**：tushare 仅有 Python SDK，落地拉取链路（`scripts\v2\落地\` 的 T1 日切片 / T3 因子）维持 Python
2. **测试与质检**：口径原型、正确性 oracle、`scripts\v2\质检\` 全套（验证属于测试范畴）
3. **临时探查**：工作区任务目录内的 `_` 前缀脚本，一次性，可整体清理
4. **应用**（2026-09-21 用户决策新增）：`apps\` 下的交互式工具——交易模拟训练
   `apps\sim_train\`（CLI + Python 库）；只读业务库/指标库，重计算走 DuckDB SQL，
   用户数据在各自 `data\`（不入 git）

- 禁止把 Python 计算逻辑固化为新正式资产：`scripts\` 下**不再新增** Python 正式计算脚本
- 存量例外：`派生频率落地.py` 等 SQL 编排脚本维持运行，**需要实质修改时优先迁移为 md_tools 子命令**

### 三、栈分层原则

1. **口径在 Python，实现在 Rust，验证在 Python**：公式先在 Python 打样并冻结数值口径
   （pandas / DuckDB SQL 均可），Rust 实现后与 oracle 比对（逐位或 ≤1e-9），一致才上线——
   「Python 打样 → Rust 转正 → 两侧互验」三步缺一不可
2. **制品模式**：编译频率 = 引擎改动频率，与数据规模、日更频率无关；
   性能优化先实测（同机对比）再动手，不凭感觉
3. **性能敏感路径禁用 Python 循环**：递归指标等 O(n) 全库扫描必须在 Rust 或 DuckDB SQL 内完成；
   Python 只做一次性、小数据、分钟级以内的活

## 关键路径

| 内容 | 路径 |
|:--|:--|
| 数据（v1 事实层，已冻结） | `F:\A-data\parquet\1min\<ts_code 替换.为_>.parquet`（止 2026-09-16；5/15/30/60min 派生目录已移入 F 盘回收站待处置，`minute_5/15/30/60` 四个视图当前不可用）|
| 数据（v2 事实层） | `F:\A-data\parquet_v2\{1min\<月或日>,adj_factor\<年>,<财务表>\<年>}.parquet`（月分区 + 当月按日；财务九表 income/balancesheet/cashflow/fina_indicator/express/forecast/fina_audit/fina_mainbz/disclosure_date 按报告期年分区，约 311 万行）|
| 查询入口（v1） | `F:\A-data\minute.duckdb`（视图 `minute_1/5/15/30/60` + `basic_stock`/`trade_calendar`/`pull_plan`）|
| 查询入口（v2 业务层） | `F:\A-data\minute_v2.duckdb`（表 `minute_1_adj` 后复权1min / `minute_5_adj`·`minute_15_adj`·`minute_30_adj`·`day_adj` 派生频率 / `import_log` / `stock_universe` / `factor_gap`；视图 `raw_1min`、`raw_adj_factor`、`week_adj` 周K、`minute_60_adj` 60min(30min 两桶合成) + 财务九表同名视图）|
| 指标库（v2） | `F:\A-data\indicators.duckdb`（表 `ind_day`/`ind_30min`（15/5/1min 按需构建）+ `ind_log`；由 `md_tools build-ind` 生成，时间列与业务库同名同义，指标列 MACD/KDJ/RSI/ATR）|
| 财务库（v2） | `F:\A-data\financial.duckdb`（`tsh_*`=tushare 九表冻结基线约 311 万行 / `src_gpcw`=通达信期文件列位原始层 c001.. / `dic_gpcw_item`=科目映射字典 / `v_gpcw_core`=核心科目视图 155 列(151 科目+4 key 列) / `v_ind_base`=指标基座(含同期对齐列) / `ind_calc`=自产派生指标表 39 个(roe/yoy/周转/单季等，公式注册 `dic_ind_formula`) / `ann_*`=公告事件(预告/快报/定期报告) / `ann_pdf_files`=公告 PDF 索引 / `fin_import_log`=导入记账；由 `scripts\v2\落地\财务免费源日更.py`+`财务指标工厂.py`+`财务公告流.py` 维护，代理 2026-09 到期后为财务主力库）|
| 公告 PDF | `F:\A-data\ann_pdf\<日期>\<id>.PDF`（巨潮公告原文归档，深度解析攻坚的源料层；索引在 financial.duckdb 的 `ann_pdf_files`）|
| 运行状态 | `F:\A-data\_state\`（`progress.json`=已完成, `failed.json`=失败及原因, `run*.log`=日志, `质检\`=质检与性能产物）|
| 元数据 | `F:\A-data\元数据\`（交易日历 / 全量标的_含退市 / 拉取计划 / **标的可用性 / 缺因子清单**；`_备份\`=改前备份）|
| 脚本（v1） | `F:\A-data\scripts\{拉取,聚合,校验,监控}\` |
| 脚本（v2） | `F:\A-data\scripts\v2\{落地,元数据,质检}\`；Rust 引擎 `scripts\md_tools\`（`main.rs`=分发/T0迁移/build-biz/archive-month，`ind.rs`=指标域 build-ind/query-ind）|
| 应用 | `F:\A-data\apps\sim_train\`（交易模拟训练 CLI+库：逐日/分钟回放、同行情重练、指标形态训练；只读业务库/指标库，会话数据在 `apps\sim_train\data\` 不入 git）|
| 文档 | `F:\A-data\docs\`（`迁移_20260917\` 方案与调研；`质检\` 验收报告）|
| 工作区 | `F:\A-data\工作区\<任务名>_<YYYYMMDD>\`（临时脚本 / 过程文件 / 交付物，见下节）|

## 临时与过程文件存放约定

> 参照 `D:\CHESHI\工作区` 的既有惯例提炼。**凡在本库产生的临时脚本、中间数据、过程记录，
> 一律落到任务目录内，不得散落在库根、`parquet\`、`scripts\`、`元数据\` 等正式目录下。**

### 一、目录规则：一任务一目录

```
F:\A-data\工作区\<任务名>_<YYYYMMDD>\
├── <主题>_<YYYYMMDD>.md            ← 正式交付物（报告 / 清单）
├── <主题>_<YYYYMMDD>.csv           ← 交付数据，与 md 成对产出
├── 01_<步骤名>.py                  ← 过程脚本，两位序号 = 执行顺序
├── 01_<步骤名>_结果.txt            ← 该脚本的输出，与脚本同名配对
├── 02_<步骤名>.py
├── 02_<步骤名>_结果.txt
├── _<中间数据>.json                ← 过程文件：`_` 前缀，可整体清理
└── 过程记录\                        ← 过程文件多时归拢（其内可再分 `中间数据\`）
```

- **任务名用中文**；需区分批次时加日期后缀：`分钟库体检_20260917`、`数据源探测_202607`
- 同一任务的**全部**产物都在其目录内 —— **目录即交付边界**
- 正式脚本（`scripts\` 下的运维脚本）不进工作区；工作区只放**一次性/探查性**代码
- **判据（写代码前先问自己）**：这段代码**需要第二次运行吗**？
  - 需要 → 正式资产 → `scripts\`（v1 用 `scripts\<职能>\`；v2 用 `scripts\v2\<职能>\`）
  - 不需要（看完就完）→ 工作区任务目录
- **反例（2026-09-18 踩过）**：T1 日更脚本、T3 因子脚本、Rust 复权引擎最初写进
  `工作区\架构迁移_20260917\`。工作区目录名带日期 = 可归档可清理，
  **一旦清理，日更链路与复权引擎会一起消失**。已归置到 `scripts\v2\` 与 `scripts\md_tools\`

### 二、命名规则

| 类别 | 规则 | 示例 |
|:--|:--|:--|
| 过程脚本 | `NN_<中文动作>.py`，两位序号，序号即执行顺序 | `01_通道能力探测.py` |
| 脚本输出 | `<同序号>_<同步骤名>_结果.txt`，与脚本配对 | `01_通道能力探测_结果.txt` |
| 分支步骤 | 序号后追加小写字母 | `05b_收益归因.py` |
| 过程 / 中间文件 | **`_` 前缀**，标记「可清理、非交付」 | `_图表数据.json`、`_进度快照.txt` |
| 正式交付物 | 无前缀，**中文主题 + 日期**，csv / md 成对 | `A股T0ETF全清单_20260917.md` |
| 进度 / 汇报 | `<主题>_YYYYMMDD_HHMM.md`，天然可排序 | `拉取进度汇报_20260917_1133.md` |

**一句话判据**：文件名以 `_` 开头 = 过程文件；不带 `_` 且带日期 = 交付物。

### 三、存放边界

- ✅ 合格：任务目录内自由放置
- 📁 需归拢：同一任务的文件超过 ~30 个 → 按类分 `过程记录\`、`中间数据\` 子目录
- ❌ 禁止：在 `F:\A-data\` 根、`scripts\`、`元数据\`、`parquet\`、`docs\` 下新增临时文件
- 🧹 收尾：任务完成后交付物留在任务目录；确认无用后 `_` 前缀文件可**整体删除**

### 四、反例（历史遗留，勿效仿）

- `D:\CHESHI\工作区\ETF轮动回测\`：121 个文件全平铺，`_` 与正式文件混杂，无子目录
- `复核.py / 复核2.py / 复核3.py`：用数字后缀迭代版本 → 应改用 `01_ / 02_` 序号
- 顶层散落 `.zip`、孤立 `.txt`：不属于任何任务却堆在容器根

## 数据规格速查

- 字段：`ts_code, trade_time, open, high, low, close, vol, amount`
- 每日根数：1min=241、5min=48、15min=16、30min=8、60min=4（09:30~11:30 / 13:00~15:00）
- 时间戳 = K 线**起始**时刻（15min 首根 label=09:45，覆盖 09:30~09:45，含 09:30 集合竞价根）
- 不复权；`vol/amount` 为 tushare 原始单位**未换算**（⚠️ 股/手未验证）
- 截止 2026-09-16 15:00；63 只确认无数据（62 只 2009 前退市 + `832317.BJ`）
- 北交所部分标的含 15:01~15:30 盘后固定价格分钟根（会话外），聚合时并入 15:00 根

## 高频任务配方

### 查询
```python
import duckdb
con = duckdb.connect(r'F:\A-data\minute.duckdb', read_only=True)
con.execute("PRAGMA preserve_insertion_order=false")   # 大结果集必加
con.execute("SELECT * FROM minute_15 WHERE ts_code='600519.SH' ORDER BY trade_time").fetchdf()
```

### 日更（交易日 15:40 后）
```bash
D:\CHESHI\.venv\Scripts\python.exe F:\A-data\scripts\拉取\尾部增量补拉.py --workers 8 --stocks-in-flight 4
```
- 幂等：按每只自身 footer 上限决定补什么；拉取终点自动封顶到退市日
- ⚠️ 跑早了（tushare 当日数据未发布）会漏当日 → **事后重跑一次即补上**
- 跑完跑 `scripts\校验\59_停电后完整性校验.py` 抽检

### 补拉指定标的
```bash
# 若该标的曾在 failed.json 里：先从 progress.json 的 done 移除，再：
D:\CHESHI\.venv\Scripts\python.exe F:\A-data\scripts\拉取\pull_1min_v2_段级并发.py --codes "600519.SH"
```

### 数据对齐到统一截止日
改 `scripts\校验\66_对齐截止日.py` 里的 `CUTOFF` 后运行（幂等，可重复跑；仅供 v1 冻结层收尾用）。

### 1min 变更后重建派生数据
```bash
D:\CHESHI\.venv\Scripts\python.exe F:\A-data\scripts\聚合\由1min生成多频率.py   # ~75 分钟
D:\CHESHI\.venv\Scripts\python.exe F:\A-data\scripts\聚合\建立查询入口.py       # 秒级，幂等
```

### 验证（改完数据/怀疑数据问题时必跑）
```bash
D:\CHESHI\.venv\Scripts\python.exe F:\A-data\scripts\校验\59_停电后完整性校验.py    # 断电/中断后
D:\CHESHI\.venv\Scripts\python.exe F:\A-data\scripts\校验\67_聚合准确性验证.py      # 聚合后（双路径：独立重算+外部真值）
```

### v2 管线（parquet_v2 事实层 → minute_v2 业务层）

```bash
# v2 用自包含环境（含 duckdb / pyarrow / pandas / tushare，不依赖 D:\CHESHI\.venv）
set PY=F:\A-data\.venv\Scripts\python.exe

# ① 日更落地：拉当日 → 写 parquet_v2\1min\<月>\<日>.parquet（全市场单日一文件）
%PY% F:\A-data\scripts\v2\落地\日切片落地.py
%PY% F:\A-data\scripts\v2\落地\日切片落地.py --dry-run       # 只看缺哪些交易日

# ② 复权因子：按日增量（1 请求拉全市场当日，合并进年文件；原子写）
%PY% F:\A-data\scripts\v2\落地\复权因子落地.py --日期 20260918
%PY% F:\A-data\scripts\v2\落地\复权因子落地.py --补漏          # 只拉因子表里缺的标的

# ③ 复权入库（业务层，Rust 引擎；import_log 幂等，重复跑自动跳过）
F:\A-data\scripts\md_tools\target\release\md_tools.exe build-biz --date 20260918
F:\A-data\scripts\md_tools\target\release\md_tools.exe build-biz --date 20260918 --force  # 重拉已入库日的重导(先删该日旧数据)
F:\A-data\scripts\md_tools\target\release\md_tools.exe build-biz --full   # 全量 32 分钟，逐月提交可续跑
#    改了 Rust 源码后：%PY% F:\A-data\scripts\md_tools\build.py build --release（增量实测 ~11 秒）

# ③b 派生频率（5/15/30min + 日K 物化表 + week_adj 周K视图 + minute_60_adj 60min视图；无参数=对账自动补缺，幂等可续跑）
%PY% F:\A-data\scripts\v2\落地\派生频率落地.py            # 日更秒级；首跑全量约 20~40 分钟
%PY% F:\A-data\scripts\v2\落地\派生频率落地.py --date 20260918 --force   # 单日重算(修复用)

# ③c 月归档（M2：日切片 → 月文件；先写月文件、校验行数/量/区间、再删日文件）
F:\A-data\scripts\md_tools\target\release\md_tools.exe archive-month --ym 202609 --dry-run
F:\A-data\scripts\md_tools\target\release\md_tools.exe archive-month --ym 202609
#    次月首个交易日执行一次（当月被拒：日更仍在写）；例：2026-10 首个交易日归档 2026-09

# ⑥ 指标计算（Rust 引擎 build-ind；MACD(12,26,9)/KDJ(9,3,3)/RSI(6,12,24)/ATR(14)，幂等）
md_tools.exe build-ind --freq day --date 20260919         # 日更（秒级，900 根预热接力）
md_tools.exe build-ind --freq 30min --date 20260919       # 30min 同；day/30min 已建，15/5/1min 按需
md_tools.exe build-ind --freq day --full                  # 全量（day ~45 秒 / 30min ~9 分钟）
#    参数：--freq day|30min|15min|5min|1min、--full/--date/--start+--end、--codes、
#          --warmup(默认900)、--force、--dry-run、--out、--biz
#    口径 oracle 互验：工作区\指标库_20260919\01_指标互验.py（实测最差相对差 ~5e-14）

# ⑦ 指标现算查询（query-ind；不进指标库、不记账，任意频率/标的集/区间）
md_tools.exe query-ind --freq 1min --codes 601138.SH --date 20260803              # 直接打印 CSV
md_tools.exe query-ind --freq 5min --codes A,B --start 20260101 --end 20260918 --out r.parquet
md_tools.exe query-ind --freq day --start 20240101 --end 20260918 --out r.duckdb  # 落库可查
#    输出按扩展名：无 --out=stdout；.csv/.parquet/.duckdb；区间值由 900 根预热接力，与全量差 ≤1e-9
#    单只短窗毫秒级；全市场 1min 长区间可达数亿行，务必 --out 落盘

# ④ 质检与健康检查（改完数据必跑）
%PY% F:\A-data\scripts\v2\质检\run_all.py      # T1~T6 全套，约 80 秒
%PY% F:\A-data\scripts\v2\质检\健康检查.py      # 3 秒；状态写 _state\v2_health.json
%PY% F:\A-data\scripts\v2\质检\性能验收.py      # 业务层 vs 事实层 × 6 类查询矩阵

# ⑤ 元数据变更后同步到业务库（stock_universe / factor_gap）
%PY% F:\A-data\scripts\v2\元数据\同步元数据表.py

# ⑧ 财务数据九表（tushare 代理链路；代理 2026-09 月租到期后停更，数据已冻结为 financial.duckdb 的 tsh_* 基线）
%PY% F:\A-data\scripts\v2\落地\财务数据落地.py --增量     # 日更：vip 按报告期拉当期+上期全市场，约 5~15 分钟（幂等）
%PY% F:\A-data\scripts\v2\落地\财务数据落地.py --force   # 月度滚动全量（约9小时）：九表逐只全历史，兜底远期更正/audit/mainbz
%PY% F:\A-data\scripts\v2\落地\财务数据落地.py --补漏    # 只重拉各表 failed 标的（全历史）
#    vip 实测（工作区 06/07/08 探针）：六表 *_vip(period=) 在代理网关放行，9000 行/页需 offset 翻页；
#    四大报表无标的普通查询被拒（必填参数,标的）；fina_indicator_vip 不带 update_flag——
#    去重键必须含 uf+ann 双层身份（同日双版本靠 uf 区分、vip 缺 uf 行让位给富行），
#    见脚本 KEYS 注释与 dedupe_versions（2026-09-19 踩过 -4,908 与 -151,655 两次折叠，已恢复至 50.8 万）

# ⑨ 财务免费源日更（通达信 gpcw 期文件 → financial.duckdb；代理到期后的财务主力链路，免费 TCP 7709 不限频）
%PY% F:\A-data\scripts\v2\落地\财务免费源日更.py          # 日更：1 次 TCP 拿全清单 hash，只导有变化的期文件（含老期更正）
%PY% F:\A-data\scripts\v2\落地\财务免费源日更.py --回填   # 全量回填 120 期（实测可用期数，1990~最新，幂等，断点续跑）
%PY% F:\A-data\scripts\v2\落地\财务免费源日更.py --重建视图  # 按 dic_gpcw_item 重建 v_gpcw_core
%PY% F:\A-data\scripts\v2\落地\财务指标工厂.py            # gpcw 三大报表 → ind_calc 派生指标表（39 指标，秒级，公式注册在 dic_ind_formula）
%PY% F:\A-data\scripts\v2\落地\财务公告流.py             # 巨潮公告事件日更（业绩预告/快报/定期报告 → ann_*；验证门 94% 命中基线）
%PY% F:\A-data\scripts\v2\落地\公告PDF归档.py            # 公告原文 PDF 归档 → ann_pdf\（限速 1.5s/个，深度解析源料层）
%PY% F:\A-data\scripts\v2\落地\公告PDF归档.py --清理 --止 20260630   # 季度更替时清理上季 PDF（索引永久保留）

# ⑩ 分钟数据免费增量 + 全链路日更（沪深在市；北交所与 amount 为已知缺口，见开发计划表第五章）
#    ⚠️ 本机计划任务中未挂此自动化（2026-09-21 核验 370 个任务无一指向）；当前靠人工按序执行
#    日更顺序（八步串行）：分钟腾讯日更 → 通道巡检 → 因子(tushare --日期,代理到期降级 xdxr 延续)
#    → build-biz --date → 派生频率落地(对账) → build-ind day/30min → 财务域四步 → 财务质检
#    ⚠️ 复权因子落地.py 参数是「--日期」（传成 --date 不识别会误触全量逐只拉取，踩过）
%PY% F:\A-data\scripts\v2\落地\分钟腾讯日更.py       # 腾讯 m1 日更：缺失日自动回补（800 根≈3.3 日深度，幂等）
%PY% F:\A-data\scripts\v2\落地\分钟腾讯日更.py --验证 20260916   # 重拉指定日与已入库切片逐值比对
%PY% F:\A-data\scripts\v2\落地\复权因子xdxr.py --校准  # 因子公式校准（vs tushare 基线 96.6%@1e-3，分红源差 3.4% 已知）
%PY% F:\A-data\scripts\v2\落地\复权因子xdxr.py             # 延续模式：基线末值起累乘新除权事件（接缝连续由构造保证）
%PY% F:\A-data\scripts\v2\质检\通道巡检.py           # 四通道探活（腾讯/东财/tdx bars/xdxr）→ _state\分钟\通道健康.json
#    ⚠️ 腾讯请求必须 trust_env=False；深度 800 根容忍漏拉 3 天；vol 手×100=股；无 amount(估算 vol×close)
#    ⚠️ xdxr 公式 96.6% 命中（分红数值源差），自动延续被校准门拒绝，10 月起作降级源用前先复核
#    ⚠️ 巨潮混有港股 5 位码须过滤；北交所 920 段须先于 9 开头 SH 判断
#    ⚠️ PDF 按季滚动存储（当季解析用，下季清理；索引永久，扩容后再议批量存储）
#    📋 文本解析系统的开发计划表：docs\开发计划_文本解析与财务系统.md（P0=预告/快报数值解析）
#    原始层按列位存储（c001..），期文件新增列自动扩表；映射错位改字典后重建视图，永不用重下
#    ⚠️ columns.py[0]='report_date'，c001=CN[1]（建字典时偏移一位会全表错行，踩过）；
#    ⚠️ 个别列名错位（"营业利润"列实测装的是单季值），字典 verified=false 的列禁用，用前先锚点校验
#    指标口径（校准实证）：比率类存百分数、周转/每股类存原值；roe=2×归母净利/(期末+期初权益)×100；
#    adminexp_of_gr=(管理+研发)/营收；yoy 必须按去年同期对齐（不能 lag 错位）
```

- ⚠️ **同一 token 的拉取任务永不并行**（互相限频，失败会成片出现，实测 1547 只）
- 派生频率口径：后复权、时间戳=**桶结束时刻**（5min 首根 label=09:35 含集合竞价根；
  尾根 15:00 含北交所盘后折入），与 v1 聚合线及 tushare 原生多分钟线一致。
  日更顺序 `build-biz` → `派生频率落地` → `build-ind`，漏跑派生会被 T5/健康检查告警
- 指标口径：ewm 严格对齐 **pandas 默认（adjust=False + ignore_na=False）**——含 NaN 间隙时
  old_wt 每根衰减、有效根归一化混合（详见 `md_tools` build-ind 注释与互验脚本）；
  增量以 900 根预热接力，与全量重算差 ≤1e-9（实测 ~5e-14）
- ⚠️ **业务库写时独占**：`build-biz` 运行期间，其他进程连只读都打不开（报 `另一个程序正在使用此文件`）
- ⚠️ v2 业务的性能取舍：**单只/短窗口查业务层**（快 2~34 倍）；
  **大时间窗全市场扫描查事实层**（快 10 倍，按月/日分区天然剪枝）

## 已知陷阱（历史踩过，勿重蹈）

- `progress.json` 与磁盘文件命名不同（点 vs 下划线）→ 校验前先归一化，否则报出上千条假差异
- 交易日池在**脚本启动时冻结** → 长跑必有尾部缺口 → 跑完必须做增量补拉
- 拉取终点须**封顶到退市日**，否则退市股产生大量空请求（曾浪费 69% 容量）
- 判限速：单次读数噪声极大（实测 0.85~29.9s）；用 `trade_cal`（轻量）做探针、
  `54_测速追踪.py` 三取中位、`65_限速趋势.py` 看趋势；系统刚重启后的窗口不可判定
- 断电/重启归因看事件日志：`ID=1074`+`TrustedInstaller`=更新重启；
  `ID=41` 且 `BugcheckCode=0`+`PowerButtonTimestamp=0`=纯硬断电（查 UPS/供电）
- 本机 PowerShell 不回传 stdout → `| Out-File` 落盘再读；bash 的 `tasklist` 恒返回空 →
  判进程存活用 PowerShell `Get-Process`
- **「上限落后」≠「数据缺口」**（2026-09-17 逐只定性）→ 293 只上限落后的标的实测
  **全部**为退市 / 停牌 / 未上市，**真缺口 0 只**。`delist_date` 是**摘牌日**、晚于最后交易日，
  退市股「上限比 delist_date 早 1~3 天」属正常。**别按 delist_date 去补拉。**
- **判缺口必须带成交量**（同日踩坑，曾误报 14 只）→ 停牌股会返回**零成交占位 K 线**
  （通达信 `Volume=0`；tushare daily 有记录但 `vol=0`）。只看「某日有没有记录」会把停牌当缺口。
  ✅ 正确判据：**库内上限之后是否存在 `vol > 0` 的交易日**。
- **上限一致 ≠ 数据完整**（同日普查）→ 13 只标的 footer 上限都是最新日、看似完好，
  实则 2026-09-11 整日 `close=NULL`（241 根空壳）且已传染 5/15/30/60min。
  **上限扫描查不出来，必须查 parquet 的 `null_count`**。
  ⚠️ 陷阱里还有陷阱：整列全 null 时 `statistics` 可能为 `None`，会漏检（`301686.SZ` 即如此）。
- **tushare 限频窗口是分钟级**（v2 迁移期，2026-09-18）→ 重试退避 1~3s 全部落回
  同一个耗尽的窗口，3 次重试全灭记 FAIL（首轮 1547 只、重拉 307 只）。
  ✅ 修法：全局限速（令牌桶）+ 撞"您请求速度过快"退避 30~45s；已修入
  `scripts\v2\落地\复权因子落地.py`。同 token 的多个拉取任务并行会互相限频，**永不并行**。
- **判"源端无数据"必须在无竞争环境下验证**（同日）→ 限频墙上的失败与
  "真没数据"症状难分；000787/000805/301686 三只此前反复 FAIL，
  无竞争下干净返回空 → 确认源端无因子。
- **tushare 财务接口"默认不显示"字段必须显式传 fields**（2026-09-19）→
  income/balancesheet/financial_indicator/express 默认仅返回 85/137/99/15 列
  （文档全量 91/157/168/32，缺的含 q_roe/roe_avg/roic_yearly 等常用指标），
  不传 fields 静默缺列；全字段清单内置在 `财务数据落地.py` 的 FIELDS
- **重拉「已入库」的日切片不会自动进业务层**（2026-09-21 实锤）→ 腾讯补拉救回 9/17 的
  65 只失败码（事实层 +15,664 行），但 `build-biz` 见 `import_log` 已记账直接跳过，
  业务层静默落后一天。✅ 修复配方：`build-biz --date YYYYMMDD --force`（先删该日旧数据重导）
  → `派生频率落地 --date YYYYMMDD --force` → `build-ind --start … --end … --force`；
  日常自检用 `质检\缺口归因.py`（差额是否对平）

## 环境与运行

- 解释器：v1 链路用 `D:\CHESHI\.venv\Scripts\python.exe`；v2 自包含环境
  `F:\A-data\.venv\Scripts\python.exe`（含 duckdb/pyarrow/pandas/tushare，v2 配方统一用 %PY%）
- 代理环境变量 `HTTP_PROXY/HTTPS_PROXY` 本机不可用 → 脚本已内置清空，勿在外部设置
- 全部脚本使用 `F:\A-data` 内的**绝对路径**，可在任意工作目录运行
- 完整建设过程存档：`D:\CHESHI\工作区\分钟库建设\`（探针/排查/16 份进度汇报，只读历史）
