# apps — 应用层

与 `scripts\`（数据管道/运维）不同，本目录放**交互式应用与策略层**。

| 应用 | 说明 |
|:--|:--|
| `sim_train\` | 交易模拟训练（Python：CLI + Python 库）：逐根/逐日回放、下单、结算、同行情重练、指标形态训练、尝试对比报表、**本地 Web 控制台（serve）+ 操作台账**；交易约束（停牌/涨跌停封板不可成交，可 `--ignore-*` 关闭）。⚠️ 2026-09-23 起为独立本地仓（主仓 ignore、永不推送）；Rust 版转正后保留为**回退实现** |
| `sim_train_rs\` | sim_train 的 Rust 侧（workspace 成员）：接管 `serve` / `watch` / `tui` 等 **15 命令**（仅 `ind` 未迁；`report` 命令已迁但 **`report --out` 导出未迁** —— 传入按 `bad_args` 拒绝并提示走 Python 版）；二进制 `E:\A-data\scripts\md_tools\target\release\sim_train.exe`；跨语言契约互验 25 项测试 + 27 例 HTTP golden；`/mtw` 控制台走它 |
| `strategy\` | **策略层 Python 运行器**（2026-11-11 起随主仓 track，原独立本地仓已 subtree 并入）：loader/ctx/runner + manage 两遍管线 + 回测产物 `reports` + 股票池 universe + 快照（已退役）/研究统计；**测试总入口 `tests\run_all.py`（**59 套件**，2026-11-22 实测，退出码可作门禁）**；`python -m strategy …` 各子命令**须在 `E:\A-data\apps` 下运行**（否则 `No module named strategy`）；数据源正本 `bars="lake"` **双视图**直连（2026-09-29 定：`open/high/low/close`=后复权做信号 + `raw_*`=原始价做撮合/涨跌停/资金，`"lake2"` 为等价别名；财务 PIT 走 `fin_sql\fin_point_views.sql` 口径正本），**除权除息会计层默认开启**（`D:\A-data\fact\xdxr\`；2026-10-17 起，旧名 `parquet_v2\xdxr\`），分钟级用 `bars_intraday="lake[:5min]"`（`bars="kline"` 与 `ducklake_bt` 冻结库 2026-09-29 已退役）；策略文件在 `examples\{ashare,crypto,fut}\`（**分域**：loader 只强制校验 `examples\` 后第一段；**2026-11-22 起加密域按家族分目录** —— `examples\crypto\<家族>\<name>.py` = **正式注册**、`<家族>\versions\<name>.py` = **迭代**、`_retired\` = 退役；正式版必须带同目录 `<name>.spec.json` 声明（逻辑 / 入场 / 出场 / 参数，sidecar 不改 .py 字节 ⇒ 不破坏 `run.json.strategy_sha256` 准入绑定）；位置⇔身份与声明校验 = `apps\strategy\layout.py`，判据 = 门禁「策略库布局」第 86 域 + `tests\test_layout.py`（35 例）；家族索引见 `examples\crypto\README.md`；ashare/fut 待迁、扁平遗留目前只 WARN） |
| `strategy_rs\` | 策略层 Rust 侧（workspace 成员）：撮合引擎 binary `strategy`（子命令 **`backtest` / `pool`** —— ⚠️ `runs list` **不在 Rust 侧**，它是 Python 侧 `python -m strategy runs list`）+ 股票池 CLI `strategy pool`（12 子命令） |
| `live\` | **A 股实盘信号台**（2026-10-09 立项）：盘后跑（数据 17:30 入库后）产操作单 —— 候选清单 + 持仓退出建议（跑策略自己的 `manage()`，与回测同源）+ 组合风控读数 + T+1 复盘（纸面执行）；**信号=建议、持仓=事实、不自动下单**；`python -m live init/buy/sell/cash/positions/run/report/eval/logs/doctor`（须在 `E:\A-data\apps` 下跑），台账 `data\live.duckdb`，报告 `data\reports\<账户>\<日期>\操作单.md`；正本 `.agents\docs\实盘系统设计.md` |
| `live_crypto\` | **加密实盘**（币安 U 本位合约；与 `live\` **并列、互不 import**，故障域隔离）：`risk.py` 下单前风控闸门（`intraday` 档 = **testnet-only** 5x/3.80）+ `tick.py` 日频一轮（目标权重口径）+ `intraday.py` **5m 事件**一轮 + `reconcile.py` 本地台账 vs 交易所真值对账 + `ledger.py` 台账（含 5m 事件仓）；**策略外置** `<state>/strategies` + `deploy-strategy` 一条命令换策略；🔴 信号=建议、**不自动下单**；正本 `.agents\docs\实盘容器化.md` |
| `live_core\` | 两个实盘容器**共用**的最小原语（**不装业务逻辑**）：版本清单（`version.py`）/ 容器级健康检查（`health.py`）/ 运行锁与心跳 / 日志桥（沿用 `scripts\v2\日志.py`）；🔴「容器该不该重启」与「今天该不该出单」是两个问题 ⇒ 健康检查独立成包，`docker healthcheck` 只认退出码 |
| `dsh_data_daily\` | **数据日更载体**（DSH 原生插件：独立调度器 + GUI 仪表盘，到点直接 spawn 脚本、不经会话）：唯一真相 = 其 `tasks.json`（**17 条全 enabled**，含 `crypto-batch` 08:30 取数 + `crypto-fact` 10:40 事实链、`crypto-retry-1515` 15:15 带闸重试、`crypto-online-c8` 周日 03:00 在线对拍）；🔴 Windows `A-data *` 10 条任务全 Disabled 是**预期态、不许重建**（会与插件双跑抢 crypto 写锁）；用法 → `apps\dsh_data_daily\README.md` |
| `dsh_modes_preset\` | **三模式预设正本**（一个 bundle 声明 `dev` 开发 / `prod` 生产 / `staff` 幕僚三个 Agent 预设）：改预设走「改 `cordis.patch.yml` → `预设体检.py` → `install_bundle` → **新开会话验人格**」四步；设计正本 `.agents\docs\投资系统总纲.md` §6，驱动技能 `dev-mode` / `prod-mode` / `staff-mode` |
| `dsh_adata_console\` | **A-data 仪表台**（Host 半 + `ui\` 半；分区 = 策略研发 / 数据健康 / 门禁 / **实盘（含本机信号监测）** / K 线看板）：Host 半在进程内**只读**扫描 `报告\回测` 产物、建索引缓存、经 `/adata-console` 路由供数；实盘监测页 `monitor/{status,strategies,start,stop,once}` 起停**本机** `python -m live_crypto.monitor`（隔离根 `_state\console_monitor\<市场>`，**只出信号、不读账户、不下单**）；🔴 运行态只认 Host 的 `runningStrategy`，下拉框只表示"下一次启动谁"（2026-11-17 事故后定，见其 README）；真 GUI 判据 `node apps\dsh_adata_console\tools\verify-monitor-ui.mjs`（10 判据、零副作用）；**每轮记录带 `orders`（`schema=2`）= 怎么买 / 怎么卖**（`buy[]`/`sell[]` 按真实下单方向、`positions[]` 目标持仓、`exit` 出场规则原样、本金可改等比缩放、不代算价位；生成端 `apps\live_crypto\monitor.py::orders_block`） |
| `dsh_chart_board\` | **K 线看板 v1.4.0**（Host 半 + `ui\` 半；挂在**现有仪表台的第五个分区**「K 线看板」，不是独立 tab）：Host 经 `md_tools crypto query` 只读取 `ducklake_crypto_v2.kline`、LRU 60s 缓存、令牌+同源双栅栏，路由 `/chart-board/api/{health,markets,symbols,kline,indicators,runs,trades,cache/clear}`；UI 懒加载随包 vendor 的 **KLineChart 10.1.0**（Apache-2.0，UMD 原文 + `__ModuleLoader__` 外壳）出 K 线 + **可配置指标库**（`indicators/` 按市场→族→变体分层，12 族 14 变体，全部可调参）+ 主图/副图 ⚙ 设置（调参 / 横向边界线 / 移除）+ **回测开平仓点导入**（读 `报告\回测\...\trades.json`）+ **逐根演练**（100 USDT / 固定 10 USDT 保证金 ×10、次根开盘成交、含影线强平、结束绩效 15 项可导 CSV、B/S 标注、刷新续跑、1/2/3/空格快捷键、按需加载未来、结束弹窗再来一次、持仓强平价红线）；范围 = **只做加密**（A 股/期货无 K 线查询 CLI，`/markets` 明示 `enabled:false`）；判据 = 门禁「看板指标库」域 + 真 GUI 30 项；用法与回滚 → `apps\dsh_chart_board\README.md`，第三方义务 → 同目录 `THIRD-PARTY-NOTICES.md` |
| `research_lab\` | **研究工场**（纯 Python 运行器，无 GUI）：把「加密日频面板 → RD-Agent 假说/因子实现 → 自家口径评价 → 淘汰理由 → 报告」固化成可重跑流水线。宿主侧 `panel_crypto.py`（只读 `ducklake_crypto_v2` 造面板）/ `report.py` / `cli.py`；容器侧（镜像 `adata-rdagent:1.0.0`）`crypto_scen.py` / `crypto_runner.py`（自建 Runner，**不跑 qlib**）/ `crypto_feedback.py` / `llm_shim.py` + `oc_backend.py`（OpenCode Go 网关垫片）。过程数据全在 `工作区\研究工场\`，仓库只有代码；密钥只经 `--env-file` 注入。🔴 定位 = **假说产能 + 留痕**，不是 alpha 机器；候选 ≠ 可上线（还要 `strategy backtest` + `verdict` + 六级阶梯，Agent 不得自签上线）。正本 `.agents\docs\研究工场.md`，用法 `apps\research_lab\README.md` |

## 约定

1. **只读生产库**：应用读 `ducklake`（业务层 lake）、`ducklake_ind`（指标 lake）等 lake
   （注册项 **11 条**：biz/fin/idx/pools/ind/crypto/ann/rep/fut/tradfi/bt（**在役 10 个**，`crypto` 2026-10-02、`ann` 2026-10-05、
   `rep` 2026-10-12、`fut` 2026-10-13、`tradfi` 2026-12-05 加入），其中 **`bt` 目录已于 2026-09-29 退役删除**，注册项暂留）
   （统一挂载层 `scripts\v2\lakedb.py`，2026-09-29 五库全部 lake 化），
   一律以 `READ_ONLY` / 只读方式挂载，不写
   （lake 原生 MVCC 读写可并发；只有 `ADATA_DB_MODE=legacy` 回落单体 `.duckdb` 才有互斥语义，见 AGENTS.md 硬约束 4）
2. **用户数据与本目录分离**：应用运行产生的会话/训练记录放各自 `data\` 子目录（已 gitignore），不入库
3. **技术栈例外说明**（2026-09-21 用户决策）：AGENTS 约定"Python 只做拉取/测试/临时"，
   交互式训练应用属新类别，采用 Python（CLI + 库）；**重计算仍走 DuckDB SQL**，
   不固化批量计算逻辑；策略层与 sim_train 的长期实现均已/正在迁 Rust（`*_rs`）
4. 运行环境：`E:\A-data\.venv\Scripts\python.exe`（含 duckdb）
5. **Git 边界（2026-11-11 定）**：只有 `sim_train\` 是独立本地仓（主仓 ignore、**永不推送**）；`strategy\` / `live\` / `dsh_modes_preset\` 三仓已以 subtree 并入主仓（270 个提交全保留、原 `.git` 归档后删除），现随主仓 track；`sim_train_rs\` / `strategy_rs\` 同随主仓入远端。新增独立仓必须登记 `scripts\v2\复盘.py::SUB_REPOS`
