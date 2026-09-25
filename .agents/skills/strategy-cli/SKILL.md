---
name: strategy-cli
description: A-data 策略层 CLI 驱动手册 — strategy 研发循环(loop 六步+审阅门)、strategy_rs 撮合回测、股票池 pool 命令组、回测产物检索(runs list)、复现五件套与前复权快照铁律。当任务涉及跑回测、迭代策略、建/查股票池、检索回测产物时使用。
whenToUse: "当用户说「跑回测/迭代策略/建股票池/查回测结果/策略上机」时,或 Agent 需要驱动 F:\\A-data 策略层时。"
---

# A-data 策略层 CLI 驱动手册

> 契约正本 `.agents/docs/CLI接口规范.md`；命令/口径正本 `.agents/docs/高频任务配方.md`（策略段）+
> `.agents/docs/回测产物规范.md`；设计 `.agents/docs/sim_train迁Rust契约映射.md` 与 工作区/策略层设计_20260923。
> 两入口：`python -m strategy`（研发循环 runs，**须在 `F:\A-data\apps` 目录下执行**）与
> `apps\strategy_rs` 的 `strategy.exe`（撮合回测 + 股票池）。退出码/envelope 与数据层同契约。

## 0. 铁律（违反结果必错或必翻车）

1. **复现参数五件套缺一不可**：`fill_mode=next_open / sell_fill=close / defer_max=3 / capital=1e5 / converge=4`
   ——少一个结果就不同（defer_max 曾漏出 run.json 致 236 vs 244 笔，已补进指纹）。
2. **bars 快照必须前复权化**（每码价格 × 1/该码期末累计 adj_factor，常数缩放）：后复权价把老股
   放大到数千元/股 → "一手 100 股"预算失真 → 系统性拒单（2026-09-25 B2 实锤 +52% vs 前复权 +126%）。
   比例类指标看不出问题，只有成交数/拒单暴露。
3. **上线须人显式确认**：`candidate` 审阅点超时默认 **reject**（hypothesis=confirm / conclusion=iterate）；
   Agent 不得代替人 confirm 上线。
4. **pool refresh / 快照导出会 ATTACH 业务库只读**——避开 `build-biz`/`build-ind` 日更写入窗口；
   被锁报 rejected 不杀进程，等窗口过再跑。
5. 产物区 `报告\回测\` **不入 git**；策略级结论写 `<策略名>\NOTES.md`。

## 1. 研发循环（`python -m strategy loop …`，工作目录 `F:\A-data\apps`）

```bat
python -m strategy loop init    --work <dir> --name <n> [--baseline-id ID] [--json]
python -m strategy loop status  --work <dir> [--json]
python -m strategy loop resume  --work <dir> [--json]
python -m strategy loop step    --work <dir> <step> [--payload JSON | --payload-file F] [--ttl MIN] [--json]
python -m strategy loop review  --work <dir> --action confirm|rewrite|reject [--note TEXT] [--json]
python -m strategy loop journal --work <dir> [--since-seq N] [--json]
python -m strategy runs list [策略名] [--root DIR] [--json]   :: 产物区检索
```

- 步序（线性）：`hypothesis →[审阅A]→ code → backtest → feedback →[审阅B]→ done | iterate`；
  卡住/超时用 `loop status` 看当前点、`loop resume` 续跑、`loop review` 回应审阅门、
  `loop journal` 看全部事件（回放决策依据）。
- `loop step backtest` 自动接完整管线：策略文件 → loader → run_to_parquet →
  `strategy.exe backtest`（close 模式 + defer0）→ 摘窄指标（perf/stats）存快照/台账
  ——**代码算数，Agent 解读**；直接手跑长管线命令见 配方.md 策略回测段。

## 2. 撮合回测与产物（规范正本 `apps/strategy/reports.py`）

- 产物区：`报告\回测\<策略名>\<时刻>_<区间>_<模式>\`，每轮 9 件：
  `metrics.json / run.json / report.md / trades.json / equity_curve.csv /
  benchmark_curve.csv / decisions_final.parquet / state/（manage 三件套）`
- `run.json` 含**策略 sha256 + bars 快照 sha + 引擎 sha + 池指纹** → 任一历史 run 可回答
  "当时用了什么"；复现 = 五件套 + 同一策略/快照/引擎 sha。
- `benchmark_curve.csv` 三列（等权 buy&hold + 指数 000300.SH）；**指数库无中证800/000906**，
  000300 为价格指数不含分红；换基准传 `pl["index_code"]`。
- 策略样例 `apps\strategy\examples\`（B2 = `b2_managed.py`）；官方 run 复现实录见产物规范.md。

## 3. 股票池（`strategy pool …`，pools.duckdb）

| 命令 | 说明 |
|:--|:--|
| `init` / `list` / `log <名>` | 建库 / 池清单 / 变更留痕 |
| `import <名> <csv> --asof DATE` | 静态池（6位码自动补后缀；**pit=0 无时点，回测全程可用但有成分前视偏差**） |
| `create <名> --sql-file rule.sql` + `refresh <名>` | 规则池（**pit=1 时点正确**）；refresh 重新物化，避日更窗口 |
| `show <名> [--limit N]` / `resolve <名> --at D / --from A --to B [--format codes\|count\|json]` | 元数据+抽样 / 时点·区间解析 |
| `add/rm <名> <代码> --from D [--all]` / `drop <名> --yes` / `export <名> --out x.csv` | 手工增删 / 删池 / 导出 |

- 策略一行引用：`CONFIG.universe = ["pool:csi800_real"]`（可混 `csv:<路径>` 与裸 ts_code）；
  解析在快照导出时执行，产出代码集 + 指纹进快照 manifest。
- 迁移池 provenance：CHESHI `csi*_real` 为 2026-07-14 腾讯市值快照（无时点）。

## 4. 新增/修改本域 CLI 时

同 `.agents/docs/CLI接口规范.md`；Python 侧退出码映射 `BadArgs→2 / StrategyError→1 / 兜底→3`，
`_ok()/_err()` envelope 已在 `apps/strategy/cli.py` 固化，照抄不改 schema。
口径变更（费用/舍入/撮合规则）必须走 `crates/sim_core`（sim_train_rs 与 strategy_rs 共用，防口径分裂），
两侧 golden 互验后才能动引擎。
