# 预增池 v2 固化存档 —— 两段式：预告前置 + 正式确认（2026-09-26 定版）

> **版本**：v2 = v1（连续两期单季双增）∪ 预告前置窗口（下限法：上期正式双增 + 当季预告增类 +
> 单季净利下限>0 且环比下限>0，公告次日预入；正式财报复核不过当日出）。v2 是 v1 的严格超集。
> **状态**：已启用（`np_growth2v2_mainboard`，与 v1 池并存）。**已入 git**（2026-09-26 commit `f9e6926` 起
> 主仓追踪，2026-10-02 复核 `git ls-files` 本目录 20 个文件在册）。
> **证据**：十年 +227.4%（年化 12.6%，夏普 0.60），胜 v1 16.3pp；前置窗口组合年化 12.0%≈主池。

## 一、在役状态（2026-09-26 核验）

| 项 | 值 |
|:--|:--|
| 池名 / 类型 | `np_growth2v2_mainboard`，规则池，**pit=true**（3 列真实区间） |
| 规则 SQL | `SELECT ts_code, valid_from, valid_to FROM np_growth2v2_intervals`（侧表模式，正本 `rule.sql`） |
| 侧表 | `ducklake_pools.np_growth2v2_intervals`：4,264 条 / 2,385 只，floor=2022-01-01 |
| 期末成员 | 504 只（20260924）；floor 前 0（20211231 ✓）；预告季时点可见预入池增量（20260215：v2=373 vs v1=353） |
| 策略引用 | `CONFIG["universe"] = ["pool:np_growth2v2_mainboard"]` |
| 对照池 | `np_growth2_mainboard`（v1）原样在役，两池并存可任选/并行 |

## 二、机制与股票池系统的兼容性（审计结论）

- **池层：完全兼容 ✓**。v2 以标准规则池接入（create+refresh，csi800/v1 同路径）；两段式的全部
  时点语义保存在区间里（预入池段的 valid_from=预告生效日），`resolve --at` 逐时点消费完整可见
  （预告季中段实测 v2 比 v1 多 17~20 只预入池成员）。
- **策略引擎消费：有一个系统级边界（知情使用）**。现有快照/回测链路的 universe 解析是
  **"区间重叠并集"代码集，池区间不做逐日过滤**（**2026-09-30 起逐日约束已落地**：
  策略配 `CONFIG.universe_mode="daily"` → 数据源期物化 `bars.in_universe` 列、信号一行过滤；
  并集仍决定物化代码集）。因此：
  - 用 `pool:np_growth2v2_mainboard` 当 universe（**不带** `universe_mode="daily"`）→ 得到无幸存者偏差的
    代码全集（与 v1 几乎同集合），**两段式的提前量不会在现有回测引擎里自动生效**；
  - 要吃到提前量，两条路：a) 策略按财报季节奏调仓时用 `resolve --at <日>` 逐时点解析成员；
    b) 配 `universe_mode="daily"` 走逐日成员约束（2026-09-30 已可用，见 pool-cli 技能）；
  - 本存档的十年对拍指数是**逐日消费区间**构建的，+16.3pp 为真实机制收益。

## 三、灾难重建（`ducklake_pools` 丢失时，库根执行；2026-09-29 池库已迁 DuckLake）

```
:: 1) 侧表重建（经 lakedb 挂载池 lake 后写；确认无其它写方在跑）
python -c "import sys; sys.path.insert(0,r'F:\A-data\scripts\v2'); import duckdb,pandas as pd; \
  from lakedb import lake_attach; c=duckdb.connect(); lake_attach(c,'pools',ro=False,use=True); \
  df=pd.read_csv(r'F:\A-data\元数据\预增池_两段式v2_20260926\池备份\侧表_np_growth2v2_intervals.csv',parse_dates=['valid_from','valid_to']); \
  c.register('df',df); c.execute('CREATE OR REPLACE TABLE np_growth2v2_intervals AS SELECT * FROM df'); c.close()"
:: 2) 登记规则池
strategy.exe pool create np_growth2v2_mainboard --sql-file 元数据\预增池_两段式v2_20260926\rule.sql --desc "v2两段式:预告前置(下限法)+正式确认,主板;侧表np_growth2v2_intervals(floor 2022-01);十年+227%夏普0.60"
:: 3) 物化 + 验证（n=4264, pit=true；20260924=504 / 20211231=0）
strategy.exe pool refresh np_growth2v2_mainboard --json
strategy.exe pool resolve np_growth2v2_mainboard --at 20260924 --count --json
```

## 四、财报季刷新（4/8/10 月披露后 + 1/7/10 月预告季后均可跑）

```
python scripts/00_准备数据.py            # 事件/价格 parquet（依赖 ducklake_fin / ducklake（业务层）/ ducklake_pools）
python scripts/01_构建v2区间.py          # 下限法判定 + 前置窗口 + v2 全史区间
python scripts/03_落池.py               # floor 2022-01 写侧表 np_growth2v2_intervals
strategy.exe pool refresh np_growth2v2_mainboard --json
```

⚠ 脚本内 SRC/OUT 常量指向当时工作区路径，运行前按实际路径调整（文件头有注释）。
02_十年对拍.py 为验证脚本，刷新时不必跑。

## 五、目录清单

| 路径 | 内容 |
|:--|:--|
| `rule.sql` | 池规则 SQL 正本 |
| `池备份/` | 池元数据、成员区间（4,264）、侧表（4,264）三份 CSV 灾备 |
| `全史区间/成员区间_v2两段式_全史.csv` | v2 全史区间 14,486 条（2009 起，未 floor） |
| `scripts/` | 00 准备数据 / 01 构建 v2 区间 / 02 十年对拍 / 03 落池 / _pool_lib |
| `报告/` | v2 报告 + 对拍图 + 统计 CSV（工作区同目录副本） |

## 六、版本与已知边界

- v1 存档：`元数据/预增池_连续两期双增_v1_20260926/`；v2 定稿后 v1 池继续在役，随时可回退。
- 已知边界：预告取每(票,报告期)最新版（保守）；扭亏类未纳入；预告覆盖不均（无预告票回落 v1）；
  业绩快报留作 v3 素材；幅度类规则已证伪勿再试；组合条件后池规模 ≥200。
- 后续研究开 v3 新目录，不动本存档。
