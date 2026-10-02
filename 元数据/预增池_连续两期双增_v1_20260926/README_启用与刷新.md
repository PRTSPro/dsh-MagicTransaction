# 预增池 v1 固化存档 —— 连续两期双增（2026-09-26 定版）

> **版本**：v1 = 连续两期单季归母净利润 同比>0 且 环比>0（滚动最新两期），仅主板，公告次日生效。
> **状态**：已启用（`ducklake_pools` 在役池 `np_growth2_mainboard`；2026-09-29 由 pools.duckdb 迁入
> DuckLake，**旧单体库 `pools.duckdb` 已于同日删除** → 回滚须先从 G 盘快照恢复出旧库）。本存档保证：后续研究随便折腾，
> 若无更优结果，本版本**随时可立刻启用、可完全重建**。**已入 git**（2026-09-26 commit `f9e6926` 起主仓追踪，
> 2026-10-02 复核 `git ls-files` 本目录 64 个文件在册）。

## 一、当前在役状态（2026-09-26 核验）

| 项 | 值 |
|:--|:--|
| 池名 / 类型 | `np_growth2_mainboard`，规则池，**pit=true**（3 列真实区间） |
| 规则 SQL | `SELECT ts_code, valid_from, valid_to FROM np_growth2_intervals`（侧表模式） |
| 侧表 | `ducklake_pools.np_growth2_intervals`：4,234 条 / 2,371 只，floor=2022-01-01 |
| 期末成员 | 503 只（2026-09-24；`resolve --at 20260924 --count` 实测 ✓） |
| 策略引用 | `CONFIG["universe"] = ["pool:np_growth2_mainboard"]` |
| 证据 | 十年 +211.1%（年化 12.0%，夏普 0.58，回撤 -34.0%），胜主板等权 143.8pp，8/11 年正超额；三年 +52.8%/夏普 0.68 |

## 二、立刻启用 / 灾难重建

**场景 A：`ducklake_pools` 存在、池在役** → 无需任何操作，策略直接引用即可。
（池库丢失但只丢了单体 `pools.duckdb` 不影响——现行形态是 lake 目录。）

**场景 B：`ducklake_pools` 丢失或池被误删**，按序重建（全部命令在库根执行）：

```
:: 1) 重建侧表（从本存档 CSV；2026-09-29 起池库为 DuckLake，须经 lakedb 挂载后写）
python -c "import sys; sys.path.insert(0,r'F:\A-data\scripts\v2'); import duckdb,pandas as pd; \
  from lakedb import lake_attach; c=duckdb.connect(); lake_attach(c,'pools',ro=False,use=True); \
  df=pd.read_csv(r'F:\A-data\元数据\预增池_连续两期双增_v1_20260926\池备份\侧表_np_growth2_intervals.csv',parse_dates=['valid_from','valid_to']); \
  c.register('df',df); c.execute('CREATE OR REPLACE TABLE np_growth2_intervals AS SELECT * FROM df'); c.close()"

:: 2) 登记规则池（正本 rule.sql 在本存档根目录）
strategy.exe pool create np_growth2_mainboard --sql-file 元数据\预增池_连续两期双增_v1_20260926\rule.sql --desc "连续两期单季归母净利同比>0且环比>0(滚动),主板,公告次日生效;侧表np_growth2_intervals(floor 2022-01);v1存档 20260926"

:: 3) 物化 + 验证（应为 n=4234, pit=true；resolve 20260924=503 / 20211231=0）
strategy.exe pool refresh np_growth2_mainboard --json
strategy.exe pool resolve np_growth2_mainboard --at 20260924 --count --json
strategy.exe pool resolve np_growth2_mainboard --at 20211231 --count --json
```

> 极端兜底：连侧表 CSV 都丢了时，`池成员_np_growth2_mainboard.csv`（4,234 条成员区间）可经
> 静态方式人工恢复成员（但会丢 pit 语义，仅作最后手段）。
> ⚠️ lake 写入前确认没有别的写方在跑（catalog.db 是 SQLite WAL 单写者）；旧单体库**已于 2026-09-29 删除**，
> `ADATA_DB_MODE=legacy` 现**仅在从快照恢复出旧库后**才可用（否则挂载即报错）。

## 三、财报季刷新（每年 4/8/10 月披露后）

```
python  scripts/00_准备数据.py           # 重建事件/价格 parquet（读 ducklake_fin + ducklake（业务层）+ ducklake_pools）
python  scripts/01_生成区间与指数.py      # 重算全史区间 CSV + 指数图
python  scripts/02_落地区间表.py          # floor 2022-01 后写侧表
strategy.exe pool refresh np_growth2_mainboard --json
```

⚠ 脚本内 OUT/SRC 常量指向当时的工作区任务目录，运行前按当前路径改三处常量（文件头有注释）。
依赖顺序：01 依赖 00 的 parquet；02 依赖 01 的全史 CSV；refresh 读侧表。

## 四、目录清单

| 路径 | 内容 |
|:--|:--|
| `rule.sql` | 池规则 SQL 正本（与在役池 rule_sql 一致） |
| `池备份/` | 池元数据、成员区间（4,234）、侧表（4,234）三份 CSV 灾备 |
| `全史区间/成员区间_连续两期双增_全史.csv` | v1 研究口径全史区间 14,320 条（2009 起，未 floor） |
| `scripts/` | 00_准备数据 / 01_生成区间与指数 / 02_落地区间表 / _pool_lib |
| `报告/连续年报预增池指数_20260926/` | 第 1 轮：口径指数验证（+43.7%，oracle 对拍） |
| `报告/预增池画像与规则优化_20260926/` | 第 2 轮：画像 + 16 变体（E1 当选依据；E4 过拟合陷阱记录） |
| `报告/连续两期预增池_20260926/` | 第 3 轮：建池落地（落地记录、三年 +52.8% 正式图） |
| `报告/连续两期池增速幅度分析_20260926/` | 第 4 轮：幅度无增量（环比零/同比倒U不显著→规则不变） |
| `报告/连续两期池十年表现_20260926/` | 第 5 轮：十年 +211.1%（跨周期验证、分年、口径注记） |

## 五、后续研究的版本约定

- 后续研究（E1Q1、行业过滤、择时叠加等）一律**新开 v2 目录**，不得改动本存档任何文件；
- v2 若胜出：按 v2 规则重跑区间 → 新侧表（新表名）→ 新池名或 refresh 前先备份本存档；
- v2 若不胜：本存档 + 在役池原样可用，零迁移成本。
- 已知未采纳项（勿重复测试）：幅度阈值（S1~S3）、流动性过滤（等权下负贡献）、剔次新、
  一季报豁免、连续 3 期以上（E4 小样本陷阱）。
