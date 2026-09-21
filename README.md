# A-data 分钟库

A 股分钟级行情数据库（Parquet 落地 + DuckDB 查询入口）。当前为**双时代结构**：

| 层 | 定位 | 内容 | 截止 |
|:--|:--|:--|:--|
| **v1 冻结层** | 历史只读 | `parquet\1min\` 5841 文件（3,529,767,283 行，不复权）；`minute.duckdb` | 2026-09-16 |
| **v2 活层** | 生产主线 | `parquet_v2\`（月分区事实层）+ `minute_v2.duckdb`（后复权/派生）+ `indicators.duckdb` + `financial.duckdb` | 2026-09-18 |

> ⚠️ v1 的 5/15/30/60min 派生目录已于 2026-09-19 移入 F 盘回收站待处置，
> `minute.duckdb` 中除 `minute_1` 外的四个视图当前**不可用**（数据退役决策见 `工作区\开发收敛盘点_20260921\`）。
> 派生频率请一律使用 v2（后复权口径，见下）。

---

## 1. 数据资产

### v1 冻结层

| 项 | 说明 |
|:--|:--|
| 数据 | `parquet\1min\<ts_code 替换.为_>.parquet`，字段 `ts_code, trade_time, open, high, low, close, vol, amount` |
| 规模 | 5841 只 × 2009-01-05 ~ 2026-09-16，3,529,767,283 行，~62 GB |
| 查询 | `minute.duckdb`：视图 `minute_1`（可用）；`basic_stock` / `trade_calendar` / `pull_plan` |
| 无数据标的 | 63 只（62 只 2009 前退市 + `832317.BJ`），明细 `_state\failed.json` |
| 口径 | 不复权；时间戳 = K 线**起始**时刻；`vol/amount` 原始单位未换算 |

### v2 活层

| 库 / 目录 | 内容 | 规模（2026-09-21 实测） |
|:--|:--|:--|
| `parquet_v2\1min\` | 事实层原始 1min：历史月 `data.parquet` + 当月日切片 | 3,532,441,177 行，至 9/18 |
| `parquet_v2\adj_factor\` | 复权因子年文件 | 15,442,840 行，至 20260918 |
| `minute_v2.duckdb` | `minute_1_adj`（后复权）＋ `minute_5/15/30_adj`、`day_adj` 物化表；视图 `minute_60_adj`（60min）、`week_adj`（周K）、`raw_1min`、`raw_adj_factor`；`import_log` 记账；`stock_universe` / `factor_gap` 元数据表 | 151.1 GB，至 9/18 |
| `indicators.duckdb` | `ind_day` / `ind_30min`（15/5/1min 按需）＋ `ind_log`；指标 MACD(12,26,9)/KDJ(9,3,3)/RSI(6,12,24)/ATR(14) | 17.9 GB，至 9/18 |
| `financial.duckdb` | `tsh_*` tushare 九表冻结基线（~311 万行，止 2026-09-19）；`src_gpcw` 通达信期文件 120 期原始层；`dic_gpcw_item` 字典；`v_gpcw_core` 核心视图；`ind_calc` 39 个自产指标；`ann_*` 公告事件；`ann_pdf_files` PDF 索引 | 1.6 GB |
| `ann_pdf\` | 公告原文 PDF 滚动归档（按季清理文件，索引永久） | — |

**v2 口径**（与 v1 的关键差异）：
- 价格为**后复权**（`原始价 × adj_factor`）；派生频率时间戳 = **桶结束时刻**
  （5min 首根 label=09:35 含集合竞价根；60min = 10:30/11:30/14:00/15:00）
- 北交所 15:01+ 盘后根并入当日尾根；amount 为 NULL/负时归 0

## 2. 查询方式

```python
import duckdb

# v2（生产主线）：后复权 1min / 派生 / 指标
con = duckdb.connect(r'F:\A-data\minute_v2.duckdb', read_only=True)
con.execute("PRAGMA preserve_insertion_order=false")
con.execute("SELECT * FROM minute_15_adj WHERE ts_code='600519.SH' ORDER BY trade_time").fetchdf()
con.execute("SELECT * FROM minute_60_adj WHERE ts_code='600519.SH' AND trade_time >= '2026-09-17'").fetchdf()

# v1（冻结只读）
con1 = duckdb.connect(r'F:\A-data\minute.duckdb', read_only=True)
con1.execute("SELECT * FROM minute_1 WHERE ts_code='600519.SH' ORDER BY trade_time").fetchdf()
```

- 单只/短窗口查**业务层**（快 2~34 倍）；大时间窗全市场扫描查**事实层** `parquet_v2\1min\`（快 ~10 倍，分区剪枝）
- 指标现算（任意频率/标的/区间，不进库）：`md_tools.exe query-ind --freq 5min --codes 600519.SH --start 20260901 --end 20260918`
- 大结果集先 `PRAGMA preserve_insertion_order=false` 并设 `memory_limit`

## 3. 日常运维

> 完整顺序与参数见 `AGENTS.md` 配方 ⑩。**自动化尚未挂计划任务（2026-09-21 核验），当前人工按序执行。**

八步串行：`分钟腾讯日更` → `通道巡检` → 因子（`复权因子落地.py --日期` / 到期降级 `复权因子xdxr.py`）
→ `build-biz --date` → `派生频率落地` → `build-ind day/30min` → 财务域四步 → `财务质检`。

关键命令（v2 自包含环境 `F:\A-data\.venv\Scripts\python.exe`）：

```bash
set PY=F:\A-data\.venv\Scripts\python.exe
%PY% F:\A-data\scripts\v2\落地\分钟腾讯日更.py            # ① 分钟免费源日更（缺失日自动回补）
%PY% F:\A-data\scripts\v2\质检\通道巡检.py                # ② 四通道探活
%PY% F:\A-data\scripts\v2\落地\复权因子落地.py --日期 20260918   # ③a 因子（注意是 --日期）
%PY% F:\A-data\scripts\v2\落地\复权因子xdxr.py            # ③b 降级：xdxr 自算延续
F:\A-data\scripts\md_tools\target\release\md_tools.exe build-biz --date 20260918   # ④ 复权入库
F:\A-data\scripts\md_tools\target\release\md_tools.exe build-biz --date 20260918 --force   # 重拉已入库日的重导
%PY% F:\A-data\scripts\v2\落地\派生频率落地.py            # ⑤ 派生频率对账补齐（幂等）
F:\A-data\scripts\md_tools\target\release\md_tools.exe archive-month --ym 202609   # ⑤b 月归档（次月首日执行，2026-10-01 归档 202609）
F:\A-data\scripts\md_tools\target\release\md_tools.exe build-ind --freq day --date 20260918    # ⑥ 指标
F:\A-data\scripts\md_tools\target\release\md_tools.exe build-ind --freq 30min --date 20260918
%PY% F:\A-data\scripts\v2\落地\财务免费源日更.py          # ⑦a 财务免费源（gpcw）
%PY% F:\A-data\scripts\v2\落地\财务指标工厂.py            # ⑦b 自产指标
%PY% F:\A-data\scripts\v2\落地\财务公告流.py              # ⑦c 公告事件
%PY% F:\A-data\scripts\v2\质检\财务质检.py                # ⑧ 财务质检
```

- 质检：`run_all.py`（T1~T6，~80 秒）→ 结果写 `_state\质检\`；`健康检查.py`（3 秒）→ `_state\v2_health.json`
- 故障自检：`质检\缺口归因.py`（事实层 − 业务层差额是否对平）
- ⚠️ **重拉已入库日**（腾讯补拉/回溯）后业务层不会自动跟上，修复配方见 `AGENTS.md` 已知陷阱

## 4. 脚本清单

| 层 | 目录 | 说明 |
|:--|:--|:--|
| v2 落地 | `scripts\v2\落地\` | 日切片落地 / 分钟腾讯日更 / 复权因子落地 / 复权因子xdxr / 派生频率落地 / 财务数据落地 / 财务免费源日更 / 财务指标工厂 / 财务公告流 / 公告PDF归档 / 分钟备用通道 |
| v2 元数据 | `scripts\v2\元数据\` | 元数据清洗（v2 口径）/ 同步元数据表 |
| v2 质检 | `scripts\v2\质检\` | run_all + t1~t6 + 健康检查 / 性能验收 / 缺口归因 / 财务质检 / 通道巡检 |
| Rust 引擎 | `scripts\md_tools\` | `build-biz`（复权入库）/ `build-ind`（指标）/ `query-ind`（现算）/ `archive-month`（月归档）＋ T0 迁移遗留子命令 |
| 应用 | `apps\sim_train\` | 交易模拟训练（CLI+库）：逐日/分钟回放、同行情重练、指标形态训练；只读业务库/指标库 |
| v1 遗留 | `scripts\{拉取,聚合,校验,监控}\` | 冻结层时期的 tushare 拉取/聚合/校验脚本，多数随代理到期已停用 |

Rust 引擎源码改动后：`%PY% scripts\md_tools\build.py build --release`（增量 ~11 秒）。

## 5. 已知坑（务必阅读）

1. **glob 规则**：查 parquet 用 `?????????.parquet`；若用 `*.parquet` 必须过滤 `.tmp.` 半成品。
2. **命名两套**：磁盘 `000001_SZ.parquet`（下划线）vs `progress.json` 里 `000001.SZ`（点），比对前归一化。
3. **业务库写时独占**：`build-biz` / `派生频率落地` 运行期间，其他进程连只读都打不开。
4. **`stk_mins` 单次上限 8000 行且静默截断** → 拉取必须 ≤31 交易日分段（v1 遗留链路）。
5. **失败标的不自动重试**：失败码写入 `progress.json` 的 `done`，重跑前须先移除。
6. **两套 tushare token 不通用**：本库走代理（脚本内硬编码）；`quant_db` 主库走官方 `.env`。
7. **判断缺口必须带条件**：停牌股返回零成交占位 K 线 → 判据是「上限之后是否存在 `vol>0` 的交易日」；
   上限一致也可能有整日空壳（须查 `null_count`）。
8. **重拉已入库日不会被 build-biz 重导**（`import_log` 幂等跳过）→ 按 AGENTS 的修复配方手工重导。
9. **腾讯分钟源**：深度 800 根（≈3.3 交易日）；`vol` 手×100=股；无 amount（`vol×close` 估算）；不覆盖北交所。

## 6. 数据质量与验证记录

- **v1 结构验证（历史，退役前实测）**：五频率每日根数精确一致（241/48/16/8/4），行数守恒；
  聚合数值与 DuckDB 独立重算及 tushare 外部真值**全部一致**（详见 `docs\` 与 `工作区\分钟库体检_20260917\`；
  派生目录已于 2026-09-19 退役，现仅存 1min）
- **v1 断电健壮性**：3 次整机硬断电期间原子落盘（`.tmp` → `os.replace`）零损坏零残留
- **v2 质检体系**：T1 结构 / T2 全量对账 / T3 质量抽查 / T4 因子 / T5 业务层 / T6 指标库；
  差额 546,588 行构成完全对平（NULL 价占位 3,133 + 无因子 543,455，2026-09-21 实测）
- **指标口径**：ewm 严格对齐 pandas 默认（adjust=False + ignore_na=False）；增量以 900 根预热接力，
  与全量重算差 ≤1e-9（oracle 互验见 `工作区\指标库_20260919\01_指标互验.py`）
- 建设过程存档：`D:\CHESHI\工作区\分钟库建设\`（历史，只读）
