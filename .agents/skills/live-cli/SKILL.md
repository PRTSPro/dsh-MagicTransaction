---
name: live-cli
description: A-data 实盘信号台(apps\live)驱动手册。本技能应在用户要求"出今天的操作单/盘后信号/实盘信号"、"我今天该买什么/该卖什么"、"记一笔成交/我买了/我卖了/持仓多少/现金多少"、"盘中看一下/实时快照/尾盘预演/不用等日更先出信号"、"复盘一下/信号准不准/T+1 表现/灯色"、"实盘自检/doctor/守门不过"、"实盘系统怎么用/实盘对接/人工下单"时使用,或提到 python -m live、live.duckdb、操作单.md、操作单.json、snapshot/watch/run --realtime、planned_exits、盘中快照、预演信号、台账回填时使用。数据日更与行情本身走 data-cli;策略文件(信号/manage 怎么写)走 strategy-dev;回测与复现走 backtest-cli;股票池走 pool-cli。
whenToUse: '当用户说「实盘/操作单/今天买什么/该不该卖/持仓/记成交/回填/盘中/实时/快照/尾盘/预演/复盘/信号准不准/doctor/守门/人工下单」等,或 Agent 要驱动 apps\live 的 python -m live 十八个子命令、读操作单.md、回填台账、跑盘中快照与预演、排查"守门不过/rc=1"时。'
---

# A-data 实盘信号台手册(live-cli)

> 应用正本 `E:\A-data\apps\live\`(独立本地仓、**永不推送**——台账含个人交易记录);
> 设计正本 `.agents\docs\实盘系统设计.md`;用法速查 `apps\live\README.md`。
> **必须在 `E:\A-data\apps` 下运行**(否则 `No module named live`);解释器 `E:\A-data\.venv\Scripts\python.exe`。
> 契约(envelope schema=1 / 退出码 0-3)同 `.agents\docs\CLI接口规范.md`。

## 0. 铁律(违反必错)

1. **信号 = 建议,持仓 = 事实,系统不自动下单**。成交由人执行后**手工回填**(`live buy/sell`);
   报告里"计划出场已过期"就是"策略要求你卖、而台账还持着"的告警。
2. **台账是事实,持仓是派生**:持仓由 `fills` 聚合(`avg_cost`),超卖/重复录入**当场拒**(`--force` 才记两次)。
   没成交就别写;写了就等于说"我成交了"。
3. **数据守门 fail-closed**:`--date` 目标日 > 库内水位 ⇒ **rc=1 停手**,不会就近取前一天。
   日更(17:30)前要出信号 ⇒ 用 `run --realtime`(走实时通道,口径见下),**别改 `--date` 骗过守门**。
4. **预演 ≠ 正式**:`run --realtime` 的当日 bar 来自**批量快照通道**
   (`scripts\v2\落地\实时快照.py`:腾讯 `qt.gtimg.cn` **80 码/请求**,mootdx 主源可选,failover) ——
   口径 = 后复权价 = 原始价 × **上一交易日**因子(当日除权码已按 `xdxr` 排除)、**`amount` = 真实成交额(元)**、
   **盘中跑为 partial**(按**快照时间戳**判,报告标"截至 HH:MM")。
   🔴 **`ind` 当日行的列集合取策略 ind 快照 schema**（**不是 live 写死的列**）—— 2026-10-13 修：
   旧实现写死 B2 的 `ma5,ma10,ma20,ma30,pct_chg,kdj_j,atr_14`，指标集不同的策略（ETF：
   `ma20/ma60/ma120/mom250/amt20/...`）在 COPY 处 `BinderException` ⇒ rc=3，
   **`run --all --realtime` 整体不可用**。取值优先级：① 策略自己的 `fin_sql` 在注入后的 bars 上现算
   （与回测/正式**同一份 SQL** —— 生产路径走这条，实测 ETF 列集 21 列全现算、`reused_cols=[]`）
   ② `ma<N>`/`pct_chg` 现场窗口计算 ③ `kdj_j/atr_14` 现算（复刻 `ind.rs`；对拍指标库 atr_14 逐位一致 /
   kdj_j ≤8.5e-14）④ **其余列沿用上一交易日值**，**沿用清单进报告 notes**（不许静默）。
   ⚠️ **快照只有当天有效**(非当天 fail-closed,历史日走正式口径);实测 456 码 6 请求 / **0.73s**。
   **正式口径一律以 17:30 后的 `live run` 为准**;两者不一致时以正式为准并留痕。
5. **退出/风控建议走策略自己的 `manage(ctx)`**:不另写止损阈值。实盘台账 → 合成引擎口径 state 三件套
   → `strategy.managed.run_manage` ⇒ 与回测同源。策略改了止损,实盘跟着变。
6. **账户 = 账本、策略 = 代码**:`--account` 换账本(同一策略文件可用不同池跑不同账本);
   账户表记 `strategy_file/universe/params` ⇒ `run --all` 能逐账本复现。
   🔴 **`--strategy` 只认策略名/文件路径**（2026-10-13 修）：按名字解析出的 `CONFIG.name` 与所点名字
   不一致（典型形态：`b2_csi800` 是**账户别名**，注册表里指向 b2_lowvol 的冻结副本）⇒ **rc=2 fail-closed**，
   不再静默跑到别人账本（修前实测：`--strategy b2_csi800` 实际跑 b2_lowvol 账本、rc=0、报告也写进
   b2_lowvol 目录 ⇒ 决策依据错账本）。正确用法：`--strategy <策略文件|策略名> --account <账户名>`；
   给了 `--account` 时放行但 stderr 留一行 warn（不静默）。

## 1. 任务路由(先看这里)

| 用户说什么 | 跑什么 |
|:--|:--|
| "出今天的操作单/盘后信号" | `python -m live run --all`(或 `run --strategy b2_lowvol`) |
| "日更后自动出单/今天到底做哪几笔" | `live daily`(先判日更完成没,**没完成就停手**) → `live sheet`(跨账本合并成一张动作清单) |
| "日更还没跑,先出信号" | `run --strategy X --realtime`(盘中即可;取数 = **当日成分 ∪ 台账持仓**,批量快照口径) |
| "预演和正式对不对得上" | `live reconcile --strategy X --date D`(动作集合**不一致即 rc=1**,差异必须留痕) |
| "盘中看一眼" | `watch --strategy X --scope all`(持仓浮动盈亏 + 止损参考线预警) |
| "我买了/卖了/出入金" | `live buy` / `sell` / `cash`(必带 --strategy --code --date --price --qty) |
| "我录错了/这持仓不是我的" | `live undo --strategy X --code C --date D [--yes]`(默认 dry-run;删除留痕在 corrections;别拿生产账本演练) |
| "持仓多少/现金多少" | `live positions --strategy X [--json]` |
| "信号准不准/复盘" | `live eval --strategy X`(先 `--backfill --days N` 补登历史边沿,否则新系统无样本) |
| "实盘自检/上线前" | `live doctor --strategy X`(水位/除权覆盖/池覆盖/策略可加载/台账一致) |
| "之前跑过什么" | `live logs`;重看某日 `live report --strategy X --date D` |

## 2. 命令与产物

```
init | strategies | buy | sell | cash | positions | run | daily | freeze | sheet | reconcile | undo | report | eval | logs | doctor | snapshot | watch | market | news
run 旗标: --strategy F --date D --pool pool:名 --account B --json --no-report --all
         --realtime [--snapshot F] [--scope held|pool|all] [--limit N]
snapshot/watch: --strategy F [--scope held|pool|all] [--limit N] [--date D] [--json]
eval: --strategy F [--window 20] [--backfill --days 60] [--json]
market: [--date D] [--json]      # 市场状态一站式(水位/宽度/判读/指数/行业/量能/两融) — 实测 ~1.1s
news:   [--days N] [--json]      # 消息面(快讯三源 → 按持仓两级关联) — 实测 ~0.6s
```

- **`market` / `news` = 「一次给全」的两个入口**（2026-10-13 加，**优先用它们**）：
  此前 Agent 问"现在A股状态"要 **26 次 `run_code` 逐项探查**（每次写 Python + duckdb 冷启动）
  ⇒ 单轮 **469.5 秒**；现在 `live market` **1.1 秒**（约 400×）。同理别逐条问消息。
  - `market` 带**判读**（普涨/分化/普跌 + 放量/缩量 + 量价背离），阈值固化在 `market.py::_regime()`
    —— 人机共用同一口径，别自己另定阈值。
  - `news` 是**两级关联**：**精确**（源侧标注 `symbols`）/ **可能**（标题正文含标的名称，
    **仅提示未证实**）—— 别把后者当事实用。事实层 `~14%` 行有 symbols 属正常
    （宏观/政策类本就不关个股；新浪源不给；东财的板块/港股已按规则丢弃）。
  - 两者的**数据都来自盘后/定时任务**：快讯由 DSH 任务「A-data 快讯拉取」按小时抓
    （工作日 9-15 + 17 点）；日线水位由日更 17:30 推进 ⇒ **盘中看 `market` 要留意水位日期**。

- 产物:报告 `apps\live\data\reports\<账户>\<日期>\操作单.md`(人读)+ `操作单.json`(机器);
  盘中 `盘中快照_HHMM.md`;快照 `data\intraday\<YYYY-MM-DD>\<HHMM>.parquet`;
  台账 `data\live.duckdb`(accounts/fills/cash_moves/signals/runs/evals/snapshots)。
- 退出码:**0** 成功 / **1** 业务失败(守门不过·台账不可解释·报告不存在·标的集空) / **2** 用法错误 / **3** 内部错误。
- 人读输出在前、`--json` 末行给 envelope;**禁止 `| tail` 吞退出码**(先看 rc 再看 JSON)。
- **子命令级 `-h/--help` 可用**（2026-10-13 修：此前 `run --help` 报 `未知参数 --help（-h 看用法）`
  而 `-h` 本身也不被接受 —— 自相矛盾，Agent 只能从本技能反推旗标）：
  `python -m live <命令> -h` 打印该命令用法并 **rc=0**；用法表里的旗标有回归钉住（不许写不存在的旗标）。

## 3. 报告怎么读(操作单.md)

| 节 | 判读 |
|:--|:--|
| 0 数据水位 | PASS/FAIL + 提示(实时预演会带"实时口径 N"行);FAIL 就别用这份单 |
| 1 今日候选 | 建议股数按 `pct_per_position × 现金` 算;**T+1 开盘**执行;无候选也显式写"无候选" |
| 2 持仓与退出建议 | "今日建议"来自策略 `manage`;**计划出场**列带 ⚠ 表示已过期(该卖没卖) |
| 3 组合风控读数 | 权益/峰值/回撤(窗口 = max(dd_peak_window,2) 交易日) |
| 4 口径与来源 | 策略 sha256 / bars 双视图 / ind 来源 / **未建模项**(T+1、涨跌停可成交性、费用、除权对台账) |

## 4. 常见故障

| 症状 | 原因 / 处置 |
|:--|:--|
| rc=1 "目标日 … > 库内水位" | 日更没跑或没跑完 ⇒ 等 17:30 后重跑;要先看就先 `run --realtime` |
| rc=1 标的集为空 | 池解析 0 行(池未刷新/区间不覆盖) ⇒ `live doctor` 看"池覆盖",必要时 `strategy pool refresh` |
| rc=1 全部取不到数据 | 实时通道挂了 ⇒ 查 `free-source-data`;或改用正式口径(等日更) |
| "卖出超过持仓" | 台账与事实不符 ⇒ 先 `live positions` 核对,别 `--force` 硬塞 |
| "疑似重复录入" | 同码同日同向同价同量已存在 ⇒ 确认真的两次才 `--force` |
| 预演与正式不一致 | 先看报告"实时口径"行(partial/成交额口径/除权/快照通道/沿用列);**以正式为准**,差异记工作区留痕 |
| `--strategy <账户名>` 报 `bad_args` | 该名字是**账户别名**（注册表里指向别的策略文件）⇒ 已 fail-closed（2026-10-13）；
  正确用法 `--strategy <策略文件|策略名> --account <账户名>` |
| fail 消息只剩 rc=1 / 输出乱码 | 非 GBK 字符（`⇒`/`⚠`）在 cp936 控制台曾让 `print` 二次崩（**消息丢失 + 退出码 2→1**）⇒ 已加固
  （`cli._harden_output`：不可编码字符降级 `?`）；仍异常就看 stderr 全文 |
| 换策略后实时通道 `BinderException` | 指标列**不再写死**（2026-10-13 修）；若仍见，说明策略 `fin_sql` 与 ind 快照不同源 ⇒ 报缺陷单 |

## 5. 分工边界

- **日更/行情/指标本身** → `data-cli`(本应用只读 lake,不写库、不跑日更);

### 数据源分流（2026-10-11 起，ETF 策略可用）

物化/水位守门**按策略的 `CONFIG["bars"]` 分流**：`bars="etf"` → ETF 事实层
`parquet_v2\etf\etf_day`，水位判 **ETF 层最新交易日**（`feeds.etf_latest_day`）；其余按 A 股
biz+ind。⚠️ 三条实测坑：
1. **策略 CONFIG 必须写 `"bars"`** —— 回测 CLI 传 `--bars etf` 时看不出来，但 live 按 CONFIG 取源
   ⇒ 缺键会退回 lake 源，拿 A 股宽表当 ETF 行情（实测 0 码 0 行而 live 仍 `ok=true`）；
2. 空物化**已 fail-closed**（0 码/0 行直接报错）——"出 0 个信号"与"今天没事做"在报告里长得一样；
3. 水位判据要按源选：用 biz/ind 判 ETF 会**假绿**（biz 到了、ETF 层没到）。
   命令：`python -m live run --strategy etf_asset_trend`（工作目录 `E:\A-data\apps`）。
- **策略文件(信号条件/manage 怎么写)** → `strategy-dev`;回测与复现 → `backtest-cli`;池 → `pool-cli`;
- **免费源协议(腾讯批量快照 / 东财 m1)** → `free-source-data`(本应用只调用 `scripts\v2\落地\实时快照.py`,
  不重写协议;分钟通道 `分钟备用通道.py` 仍服务日更/分钟级用途);
- **事实数据路由** → `investment-desk`（知识库检索/`kb advise` 证据面）；live-cli 只管**账本与操作单**；
- 测试总入口 `apps\live\tests\run_all.py [--full]`（**27 例** = 快档 17 + `--full` 10（2026-10-13 实测，
  全绿）：oracle 对拍 / 出场计划 / 未来成交隔离 / 边沿回填 / doctor / **池当日成分** /
  注入对拍×3（含 **ETF 跨策略**）/ 现算指标对拍 / **help 可达** / **账户别名 fail-closed** / **输出加固**）;
  落地层另有 `落地回归` 的 **RT-SNAP-01**（快照通道 12 条判据）;改代码后**必须**跑它,判据资产改动要留痕。