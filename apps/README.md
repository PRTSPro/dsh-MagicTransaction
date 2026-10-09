# apps — 应用层

与 `scripts\`（数据管道/运维）不同，本目录放**交互式应用与策略层**。

| 应用 | 说明 |
|:--|:--|
| `sim_train\` | 交易模拟训练（Python：CLI + Python 库）：逐根/逐日回放、下单、结算、同行情重练、指标形态训练、尝试对比报表、**本地 Web 控制台（serve）+ 操作台账**；交易约束（停牌/涨跌停封板不可成交，可 `--ignore-*` 关闭）。⚠️ 2026-09-23 起为独立本地仓（主仓 ignore、永不推送）；Rust 版转正后保留为**回退实现** |
| `sim_train_rs\` | sim_train 的 Rust 侧（workspace 成员）：接管 `serve` / `watch` / `tui` 等 **15 命令**（仅 `ind` 未迁；`report` 命令已迁但 **`report --out` 导出未迁** —— 传入按 `bad_args` 拒绝并提示走 Python 版）；二进制 `E:\A-data\scripts\md_tools\target\release\sim_train.exe`；跨语言契约互验 25 项测试 + 27 例 HTTP golden；`/mtw` 控制台走它 |
| `strategy\` | **策略层 Python 运行器**（独立本地仓、永不推送）：loader/ctx/runner + manage 两遍管线 + 回测产物 `reports` + 股票池 universe + 快照（已退役）/研究统计；**测试总入口 `tests\run_all.py`（**9 套件 309 例**，退出码可作门禁）**；`python -m strategy …` 各子命令**须在 `E:\A-data\apps` 下运行**（否则 `No module named strategy`）；数据源正本 `bars="lake"` **双视图**直连（2026-09-29 定：`open/high/low/close`=后复权做信号 + `raw_*`=原始价做撮合/涨跌停/资金，`"lake2"` 为等价别名；财务 PIT 走 `fin_sql\fin_point_views.sql` 口径正本），**除权除息会计层默认开启**（`parquet_v2\xdxr\`），分钟级用 `bars_intraday="lake[:5min]"`（`bars="kline"` 与 `ducklake_bt` 冻结库 2026-09-29 已退役）；策略文件在 `examples\{ashare,crypto}\`（**分域**：A 股 / 加密，loader 强制校验） |
| `strategy_rs\` | 策略层 Rust 侧（workspace 成员）：撮合引擎 binary `strategy`（子命令 **`backtest` / `pool`** —— ⚠️ `runs list` **不在 Rust 侧**，它是 Python 侧 `python -m strategy runs list`）+ 股票池 CLI `strategy pool`（12 子命令） |
| `live\` | **实盘信号台**（独立本地仓、永不推送；2026-10-09 立项）：盘后（数据 17:30 入库后）产操作单 —— 候选清单 + 持仓退出建议（**跑策略自己的 `manage()`**，与回测同源）+ 组合风控读数 + T+1 复盘；**信号=建议、持仓=事实、不自动下单**；命令 `python -m live init/buy/sell/cash/positions/run/report/eval/logs/doctor`（`--json` schema=1）；台账 `data\live.duckdb`、报告 `data\reports\<账户>\<日期>\操作单.md`；测试 `tests\run_all.py [--full]`（含**独立 SQL oracle 对拍**）；设计正本 `.agents\docs\实盘系统设计.md` |

## 约定

1. **只读生产库**：应用读 `ducklake`（业务层 lake）、`ducklake_ind`（指标 lake）等 lake
   （注册项七个：biz/fin/idx/pools/ind/crypto/bt（**在役 6 个**，`crypto` 2026-10-02 加入），
   其中 **`bt` 目录已于 2026-09-29 退役删除**，注册项暂留）
   （统一挂载层 `scripts\v2\lakedb.py`，2026-09-29 五库全部 lake 化），
   一律以 `READ_ONLY` / 只读方式挂载，不写
   （lake 原生 MVCC 读写可并发；只有 `ADATA_DB_MODE=legacy` 回落单体 `.duckdb` 才有互斥语义，见 AGENTS.md 硬约束 4）
2. **用户数据与本目录分离**：应用运行产生的会话/训练记录放各自 `data\` 子目录（已 gitignore），不入库
3. **技术栈例外说明**（2026-09-21 用户决策）：AGENTS 约定"Python 只做拉取/测试/临时"，
   交互式训练应用属新类别，采用 Python（CLI + 库）；**重计算仍走 DuckDB SQL**，
   不固化批量计算逻辑；策略层与 sim_train 的长期实现均已/正在迁 Rust（`*_rs`）
4. 运行环境：`E:\A-data\.venv\Scripts\python.exe`（含 duckdb）
5. **Git 边界**：`sim_train\` / `strategy\` / `live\` 为独立本地仓，主仓 ignore、**永不推送**（live 台账含个人交易记录）； 为独立本地仓，主仓 ignore、**永不推送**；`sim_train_rs\` / `strategy_rs\` 随主仓入远端
