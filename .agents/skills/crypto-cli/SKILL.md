---
name: crypto-cli
description: A-data 加密域(E:\A-data，ducklake_crypto)CLI 驱动手册。本技能应在用户要求"更新加密数据/拉币圈数据/加密日更"、"查加密行情/查 BTC/查 ETH/K线"、"加密市场总览/资金费率/年化/持仓量/多空比/主动买卖"、"跑加密回测/加密策略/做空/杠杆/强平/永续"、"加密数据状态/新鲜度"、"加密质检",或提到 md_tools crypto、加密日更.py、加密事实层.py、加密重建.py、加密质检.py、--market crypto、ducklake_crypto_v2、资金费率、标记价、维持保证金时使用。A 股行情与日更走 data-cli;A 股回测规范走 backtest-cli;策略文件开发走 strategy-dev。
whenToUse: '当用户说「更新加密数据/币圈数据更了吗/查 BTC/查 ETH/加密K线/资金费率多少/年化多少/持仓量/多空比/加密市场总览/跑个加密回测/做空/杠杆/永续/强平/加密质检」等,或 Agent 要读写 ducklake_crypto(第 6 个在役 lake,注册项第 7 条,key=crypto)、跑 scripts\v2\落地\加密日更.py 与 质检\加密质检.py、用 md_tools crypto、或 strategy backtest --market crypto 时。⚠️ 加密与 A 股是两个正交域(UTC vs Asia/Shanghai、365 vs 244),不要混用两边的口径或命令。'
---

# A-data 加密域 CLI 驱动手册

> 契约正本 `.agents\docs\CLI接口规范.md`（envelope schema=1 / 退出码 0-3）—— 与 A 股**同一套**。
> 设计正本与实施记录 → `工作区\加密支持_20261002\`；表结构、源协议、口径层与引擎细节 → `references\表结构与引擎口径.md`（**改代码前必读**）。
> 日更位置：**`data-cli` 技能的 `references\日更十步.md` 的 ⑥b 步**（独立于 A 股链路，失败不互相阻断）。
> 🟢 **2026-10-29 重建收官、写链已解闸**：`--phase cryptonight` 恢复正常（`日更机械.py --pause-status` 应报「暂停中 0」）；
> 事实层↔业务层 `--verify --against-lake` **V1~V8 全绿**、全量重刷 **757 单元 / 9.45 亿行（与事实层差 0）**、`--maintain` 后物理文件 **1,026**。
> **C3 = 13,055 存量缺口已 accepted**（架构限制，判据不放宽）⇒ 目标 ⑤ 改判「3 天：≥95% + C7/C12a/C12b 绿 + **C3 净变化 ≤ 0**」。
> 正本 = `工作区\加密业务层重建_20261028\`（方案_20261028 / 会话收尾_20261030 / 技术债结账）；三层落点与七步顺序 → `.agents\docs\加密域数据源与完整性.md` §37。

## 0. 铁律（违反必翻车）

1. **加密必须走代理**：直连对 Binance/OKX **全部超时且 DNS 被污染**（实测 `www.okx.com → 169.254.0.2`）。
   落地脚本已显式注入 Clash（`ADATA_CRYPTO_PROXY`，缺省 `http://127.0.0.1:7897`；设 `direct` 强制直连）。
   **报错先查代理开没开**，别怀疑 token/权限 —— 加密源**不需要任何 key**。
2. **时间是 UTC naive，日频 = UTC 日**，与 A 股 `Asia/Shanghai` 交易日**正交**，两边日期**不可互算**。
3. **资金费 per-8h 小数**（`0.0001`=0.01%），年化 = rate × 3 × 365。⚠️ **但周期不都是 8h**：Binance 会在高波动期把某些合约调成 **4h**（实测 20 只里 3 只是 `[0,4,8,12,16,20]`）。**要准确必须用 `--funding` 真实费率表**；`--funding-rate` 假设 8h，对 4h 合约**少收一半**。
4. **持仓量/多空比/主动买卖量交易所只保留最近 30 天** —— 更早要不到，不是缺口；`--full` 无意义。⚠️ 且窗口起点不能正好 30 天前（实测 `-30` 被拒 `code=-1130`、`-29` 可以）。
5. **逗号列表必须加引号**：`--freqs "1m,1d"`。不加引号时 PowerShell 把 `1d` 当数值字面量后缀吃掉（实收 `1m,1`）→ 报"未知周期 '1'"。
6. **写 DuckLake 禁用 `executemany`**：4320 行实测 **157 秒**且可能静默不落库；批量 `INSERT ... SELECT` 只要 **0.04 秒**。落地脚本已用后者 + 写后读回核对。
7. **退出码是成败判据**：0/1/2/3；**禁止 `| tail` 收尾**（吞退出码）。

## 1. 机器接口（与 A 股同源）

```bash
%PY% = E:\A-data\.venv\Scripts\python.exe
$MD  = E:\A-data\scripts\md_tools\target\release\md_tools.exe
$ST  = E:\A-data\scripts\md_tools\target\release\strategy.exe
```

全部支持 `--json` → **envelope schema=1 走 stdout**（人读日志走 stderr）；子命令级 `--help` 退出 0；
未知参数 fail fast（rc=2）。

> ⚠️ 两条"像 bug 其实不是"：**标的符号含 CJK 是正常的**（`牛来USDT` 等 meme 币名）；
> **统计类端点每标的单独请求**（525 只 × 3 数据集 > 240s ⇒ 补拉预算给 900s、跑不完续）。
> 细节见 `references\质检与运维.md`。⇒ 推论（2026-10-16 DEF-20261016-06）：**显式清单** `crypto:<符号串>` 的字符集是 `[A-Z0-9]{2,20}`（窄于库内真实符号集：528 只里 5 个 CJK 符号）—— 含它们的清单会被**整段拒跑**，但引擎会**点名**是哪一个（`非法符号 ['币安人生USDT']`，改前只回显整串 2374 字符）；要全池请写 **`crypto:ALL`**（现场展开，不受该字符集限制）。

| 命令 | 作用 | data 关键字段 |
|:--|:--|:--|
| `md_tools crypto status` | 各表水位/规模（**只读、不联网**） | `sections[{name,status,rows,latest,lag_hours,symbols_total,symbols_fresh,symbols_fresh_now,median_lag_hours,p90_lag_hours,watermark,status_basis}]`、`stale` |
| `md_tools crypto query` | 导出数据集（`--dataset kline\|funding`） | `dataset,symbol,freq,rows,min_ts,max_ts,out`（**`--json` 须配 `--out`**） |
| `md_tools crypto overview` | 辅助面板（最新价/24h/资金费+年化/持仓量/多空比/主动买占比） | `as_of`、`symbols[{…}]` |
| `md_tools crypto funding-validity` | 资金费**行有效性**（与引擎 `load_funding` 同一函数；B3 对拍出口） | `funding,rows_read,valid,invalid,invalid_by_reason,rows_missing,criteria,reason_codes`；`--out` 出 `symbol,funding_time,funding_rate,mark_price,is_valid,reason` |
| `md_tools status` | 全链路新鲜度；**`crypto` 节只报不判** | `summary{stale,missing,busy}` |
| `strategy backtest --market crypto` | 加密回测 | `perf{annual_days:365}`、`stats`、`crypto{funding_paid,liquidations,…}` |

> 🔴 **水位口径（2026-10-28 改，技术债 19）**：`crypto status` 的水位 = **逐标的**最后 ts 的 `中位落后(h)` / `p90` + `新鲜/总`
> （距水位 ≤6h，与 `加密质检` C7 同口径），判据 = **中位落后 > `--cadence-hours`（缺省 26h）⇒ stale**；
> `latest` / `lag_hours` 只作参考（全库 max(ts)，会被少数领先标的拉高——实测 529 只里 8 只新鲜也叫"最新"）。
> 字段全表与对拍 → `references\表结构与引擎口径.md` §10.6 + `.agents\docs\md_tools子命令速查.md` 的 `crypto` 条。

## 2. 日更（⑥b 步）

```bash
%PY% E:\A-data\scripts\v2\落地\加密日更.py            # 补最近 3 个 UTC 日缺口（幂等，可重跑）
%PY% ...\加密日更.py --dry-run                        # 只报计划，不联网不写库
%PY% ...\加密日更.py --symbols "BTCUSDT,ETHUSDT" --freqs "1m,1h,1d" --datasets "kline,funding"
%PY% ...\加密日更.py --start 2026-09-01 --end 2026-10-02
%PY% ...\加密日更.py --full                           # 全历史回补（K线/资金费可；统计类受 30 天限制）
%PY% ...\加密日更.py --raw-only …  /  --from-raw …    # 两阶段（①无锁并行取数+落层 ②单写者回放入库）；每小时机械只跑 ①（2026-10-20 老板令），② 在 23:00 的 `日更机械.py --phase cryptonight`
%PY% ...\加密日更.py --source vision --symbols all --freqs "5m" --start 2023-01 --end 2026-09  # 静态站通道（不占 weight）
```

- 🔴 **大规模回补先选通道**（2026-10-20 实战）：**`--source vision`（`data.binance.vision` 月度/日度 ZIP，CDN 静态文件、不占 API weight）** = 1.52 亿行 34 分钟；REST API 1 路 = 11.3 小时。两阶段（`--raw-only` → `--from-raw`）仍是 **API 通道**的唯一并行姿势：原始层无锁 ⇒ 可取数并行（**短时冲刺** 8 路 18.7s = 9,403 行/s；⚠️ **长跑安全并发 = 1 路，≥4 路实测 HTTP 418 封 IP** —— 短时 bench ≠ 长跑能力），`--from-raw` 单写者回放入库。⚠️ 两阶段的 `--start/--end/--freqs/--datasets` 仍须一致（原始层按**请求窗口**归档；`--from-raw` 现在会按每标的实际 cover **自动切窗**并把缺的部分显式报 `raw_missing`）。**静态站配方/对拍证据/自动切窗/两个原始层坑（cover 每标的不同、水位推进后中间洞）** → `references\质检与运维.md`「两阶段落地」「静态站通道」「原始层 cover」三节 + `.agents\docs\加密域数据源与完整性.md` §18。**funding 全史深拉**（`--funding-backfill`：归档路径已到天花板，实测逐月待办 0 个 / 广度必须靠它）→ 同文件 **§3f** + 文档 **§27**；预算饿死（`metrics` 吃掉全部 `--budget` ⇒ `funding` 每轮 `files=0` 且日志无一行）已由 `--budget-per-dataset` 修。
- 🔴 **资金费「有行但标记价无效」= 引擎眼里的缺漏**（2026-10-20）：引擎按 `mark_price` 算费、无效即**丢行**（成本静默按 0 计）；归档 `fundingRate` 无标记价、REST 对 2023 及更早给空 ⇒ 修前全库 **47.2%** 无效。判据 = `加密质检 C10`，红了就跑 `%PY% E:\A-data\scripts\v2\落地\加密归档源.py --datasets mark_price`（数据驱动待办，补完 0 文件；只补无效值）—— 口径与对拍 → `.agents\docs\加密域数据源与完整性.md` §20。
- 缺省标的 10 只主流 USDT 永续（`--symbols all` = 528 只）；**缺省周期 8 档 `1m,5m,15m,30m,1h,4h,8h,1d`** （**4h/8h 2026-10-17 才进缺省集**；1h 是回测默认粒度、2026-10-02 进 —— 同一课：不进缺省集就静默停更）；
  幂等靠 `import_log`：`ok` 跳过、`fail` 重做、**当日（UTC）永远重做**（tail-refresh）→ 失败重跑；收尾自动 `notify_backup()`

## 3. 查询与面板

```bash
$MD crypto status                                    # 人读表：各表行数/最新/滞后（kline 逐 freq 报）
$MD crypto overview [--symbols "BTCUSDT,ETHUSDT"] [--json]   # 市场总览（纯只读、不联网）
$MD crypto query --symbol BTCUSDT --freq 1m --start 2026-10-01 --end 2026-10-01 --out bars.parquet
$MD crypto query --dataset funding --symbol ETHUSDT --out funding.parquet   # 资金费（回测用）
$MD crypto query --symbol ETHUSDT --freq 1d --out eth.csv
```

- `--end` 语义 = **含当日**（`ts < end + 1 天`）；`--out` 只支持 `.parquet`/`.csv`；面板 `--` = **库内无该项**（非 0）

## 4. 加密回测

> 🔴 **研发/回测加密策略前必读**：绩效口径（逐日盯市 / 并发真限制 / 波动拖累）、契约坑（signal −1 做空、禁 import、vol vs volume、资金费 fail-closed）、三层验收与「时间错开」判据 → `references\策略研发与回测口径.md`（2026-10-26 沉淀；完整版 `报告\策略研发\加密策略研发与回测口径手册_20261026.md`）。
**策略层直跑**（推荐）：`CONFIG.bars="crypto:1h"` + `universe=["crypto:BTCUSDT,ETHUSDT"]`，`freq` 配 `60min`（语义差异与 fail-closed 边界 → `references\表结构与引擎口径.md` §8）。手搓 decisions 用引擎原生命令：
`$ST backtest --market crypto --bars bars.parquet --decisions dec.parquet --leverage 10`

**资金费三选一**（`--funding` 优先；语义边界与实测 → `references\表结构与引擎口径.md` §7）：
`$MD crypto query --dataset funding --symbol BTCUSDT --out f.parquet` 导出真实费率表 →

```bash
$ST backtest --market crypto ... --funding f.parquet      # ① 真实费率（推荐）
$ST backtest --market crypto ... --funding-rate 0.0001    # ② 固定费率（缺省；兜底/对照）
$ST backtest --market crypto ... --no-funding             # ③ 关闭（只测价格的对照）
```

⚠️ 表列契约**不可改名**（`symbol, funding_time, funding_rate, mark_price`）；缺表标的 **拒单**、表未覆盖区间（头/尾缺 >24h）**拒跑**（否则静默按 0 计，实测年化稀释 3.53×）；`crypto.funding_mode` = `real`/`fixed`/`off` —— **年化含义随口径变**（详见 `references\…` §7）。

🆕 **策略层要资金费**（2026-10-16）：`CONFIG["crypto_columns"]`（派生列）/`CONFIG["funding"]="live"`（用库内费率表）/`universe=["crypto:ALL"]`（全池）—— 口径/判据/覆盖率守门与坑 → `.agents\docs\加密域数据源与完整性.md` §12/§13；⚠️ **手搓 decisions 走 raw engine 已废**（`--size-fraction` 按剩余现金递减 ⇒ 与引擎状态分叉，实测 90%+ 拒单）；⚠️ `--maint-tiers` 覆盖 **460 个符号**（`报告\元数据\crypto\mmr_tiers.json` 实测：`n_symbols=460` / `n_with_liq_fee=460`；**`9` 是 `n_carried_over` 那个字段、不是覆盖率**），未覆盖的回落简化表并在产物 `costs.maint_tiers.symbols_uncovered` 点名（§11.3）。

**决策语义 = 目标方向协议**（复用既有 decisions 契约，不新增列）：`buy` = 目标「持多」（无仓→开多 / 持多→加多 / 持空→平空）；`sell` = 目标「持空」（无仓→开空 / 持空→加空 / 持多→平多）。⚠️ **与 A 股的 `sell`（减多头）语义不同**，拿到加密决策文件时别看错。

🔴 **`reduce_only` 决策契约（2026-10-03 review C-2）**：manage 的 `ctx.close()`（含 `target()` 平旧步）发出的决策带 `reduce_only=true`，引擎对这类决策**只允许平掉反向持仓**，空仓/已持同向**一律拒单**（进 rejects，可见）—— 两遍管线 manage 读**冻结参考态**、与终跑实时态可能分叉，而加密是目标方向协议 ⇒ 无此位时陈旧的平仓单会变成**反向开仓**（实测真实 run 125 笔成交全是 buy）。详见 `references\表结构与引擎口径.md` §8。

- bars 列契约与 A 股一致（`ts_code,time,open,high,low,close,vol,amount`）、加密无复权**不需 `raw_*`**；**装配默认排除"未走完的 UTC 当日"**（`pl["allow_partial_day"]=True` 可关）
- 🔴 **成本假设决定结论（2026-10-04 实盘保真轮）**：缺省=参考实现口径（开 taker、**平 maker**、两侧各 5bp 滑点）；实盘要显式选 `pl["exit_fill"]`/`pl["liq_fee_rate"]`/`pl["liq_forfeit_margin"]`（强平一律 taker）；实测敏感度（5m 1337 笔）平仓改 taker ⇒ **−3.02pp**、滑点关掉 ⇒ **+10.98pp**；产物 `crypto.costs` 回显口径与**未建模项**（细节 → `references\表结构与引擎口径.md` §15）
- 尺寸：`frac` = 可用现金比例（**作保证金**，仓位 = 保证金×杠杆/成交价）；`qty` = 直接数量（整数）；⚠️ `frac=1.0` 因还要留手续费**仍会被拒**（用 0.99）、杠杆 `[1,125]` 越界 fail-closed；🆕 **契约 v7**（2026-10-22）另支持 `weight`(目标权重=名义额/权益，优先于 frac/qty)/`leverage`(每笔杠杆)/`close_frac`(部分平仓)——manage ctx 对应 `target_weight/target_notional/reduce/exit_scale`，缺列行为逐字节不变 → `references\表结构与引擎口径.md` §16
- 🆕 **杠杆/强平口径加固（2026-10-23，P0/P1）**：`--notional-lev`（**目标名义 = 权益×weight×倍数**，缺省 1.0 ⇒ 零回归；`weight` 仍锁 [0,1]）· `--leverage-brackets`（逐标的杠杆档位，超限**拒单点名**、未覆盖**点名"未检测"**）· `--symbol-filters`（step/tick 取整 + **minNotional 拒单**）· `--liq-fee-fallback`（`off`/`exchange_worst`/数值）· `--liq-partial`（**跨档位仓位才可能自愈**，`not_curable_n` 是显式登记）；数据源 `scripts\v2\落地\加密杠杆与下单规则.py` → `报告\元数据\crypto\{leverage_brackets,symbol_filters}.json`；产物 `crypto.{liquidation_fee,leverage_caps,order_filters,liquidation_partial,notional_leverage}` → `.agents\docs\加密域数据源与完整性.md` §28。**策略侧同批迁移**（`crypto_trend_daily_v3` 出 `signal+weight+leverage`：`sizing_mode`/`notional_lev`/`weight_rebalance`/`rebalance_tol`）→ §29；🔴 旧 `frac` 的高读数含「**按 ts_code 字母序先到先得**」的集中度伪影（实测单笔 52% 权益 vs 设计 ~5%），**别为读数好看退回 `frac`**
- **manage 日结决策戳当日末刻 23:59:59**（照抄 A 股 15:00 会在 D 16:00 成交、而依据的 `equity[D]` 到 D 24:00 才可知 ⇒ **前视 ≤8h**；细节 → `references\表结构与引擎口径.md` §10.3）
- 年化 **365**；`--emit-state` 已支持（单开 `state_crypto`：`size` DOUBLE + `direction`，与 A 股 `qty BIGINT`/恒多头不同；持仓行 > 200 万即 bad_args）
- 🔴 **退市标的零量 bar + bars 物化不前伸**（2026-10-22 DEF-20261022-01/-04）：合约结算后源侧仍返回「最后一根 bar 的复制」（`volume=0 且 quote_volume=0`、close 冻结）⇒ 落地按「**尾部零量块 ≥ 一个完整 UTC 日**」拒收并点名（整段零量记 `ok`、不记 fail），装配侧 **1d** 再拦一道（`meta.zero_volume_dropped`）；**已入库的**用 `%PY% …\加密日更.py --purge-zero-tails --symbols "…"` 清（幂等、自取写锁、可先 `--dry-run`）—— 不清的后果是**资金费覆盖守卫 fail-closed 拒跑**（头/尾缺 >24h）。⚠️ **`REQUIRES.warmup_bars` 只到策略侧、物化起点仍是回测 `--start`** ⇒ 长窗指标（365 日 ER 分位等）前段 NULL、被 `coalesce` 成「不闸」；要前伸就声明 `CONFIG["bars_warmup_bars"]`/`bars_start`，并**自己声明冷启动**（`trade_start` 前 signal=0）、**只认窗口口径**（引擎口径把预热带算进分母）→ `.agents\docs\加密域数据源与完整性.md` §23/§24。

## 5. 质检与运维

```bash
%PY% E:\A-data\scripts\v2\质检\加密质检.py            # 离线 C1~C10（实测 ≈35 秒）；--online 加源站抽样对拍（需代理）
$MD lake-maintain --key crypto                        # 过期快照 + 无引用数据文件
$MD backup anchor                                     # 数据层锚点（含 crypto=快照数/最新）
```

- `加密质检.py` 已挂 `质检\门禁.py`（域数见 `.agents\docs\门禁域清单与演进.md`，或看门禁输出的「覆盖：N 个域」；**2026-10-18 起 AGENTS.md 不再写域数**）；`--json` → `{verdict, notes, checks, failed}`，**FAIL → rc=1**。备份：`ducklake_crypto` 随 light 档自动纳入
- 🔴 **C3 拆两桶（2026-10-15）**：**从未尝试**（账本无据 ⇒ 覆盖问题：加轮转/加预算）vs **取了但缺**（账本 ok 却缺 ⇒ 丢条问题：查落地写库）—— 两桶任一非空**仍判 FAIL**（口径未放宽）；另加「**缺口收敛**」：整天缺失数**不降反升 ⇒ 判红**，首轮无基线不判红（基线 `_state\质检\加密C3缺口基线.json`，`--no-baseline` 跳过）；**C9 周期契约（2026-10-17）**：`加密日更.DEFAULT_FREQS` 与 `BARS_PER_DAY` **键集必须全等**（现 8 档，逐日根数 4h=6 / 8h=3）—— 任一侧多/少一档即判红（="产线加档、判据没加"的机械可检版）
- 🔴 **标的池过滤（2026-10-15，D4）**：`symbol_meta` 只落「可交易 ∩ 请求」—— 非加密(`TRADIFI_*`) / 非永续 / 非 USDT / 退市停牌（`status=SETTLING|CLOSE` 或 `deliveryDate` 已过）不进轮转，**历史数据一行不删**；`--symbols all` 会打印分类计数（实测 可交易 525/927）；口径 §8 → `.agents\docs\加密域数据源与完整性.md`
- 🔴 **C4 只判结构、缺条靠 C8**（2026-10-03 重定）：FAIL 仅限「间隔众数 ∉ {1,2,4,8}h / 非整小时 / 非整分秒」；周期切换残留、次数异常日、`>24h` 空洞只记 WARN（源站全史对拍证明是交易所行为）；真缺条用 `--online --funding-xcheck N` 的**资金费集合对拍**（详见 `references\表结构与引擎口径.md` §10.6）

## 2026-10-28 P4：换库到 v2（读这段能省一次误判）

- **在役库 = `ducklake_crypto_v2`**（键仍是 `crypto`；`lakedb.LAKES` / `main.rs::LakeSpec` / `路径.py::lake_dir()` 三处同源）。
  旧库改名 `_old_ducklake_crypto_20261028` **只读保留**，**读它必须 `OVERRIDE_DATA_PATH true`**
  （DuckLake 会校验 `DATA_PATH` 与 catalog 里 `metadata.data_path` 一致，不一致直接拒）。
- `md_tools crypto status` **首行现在会打印"读库 = <目录名>"**（+ 取数时区）——
  切库/读错库这种事，先看这一行。
- **账本 `import_log` 是两层**（`granularity` 列）：`unit` = (dataset,freq,day) 一行（= 一次入库事务）、
  `symbol` = 逐标的明细（只 kline，供 C3/C12b/C14 按 (symbol,freq,day) 读）。
  两层一致性 = `加密质检` **C6b**（unit.rows 必须 == 明细 rows 之和，不等即红）。
- **`fingerprint_log` 新链从 v2 起算**：digest = `sha1(key|day|rows|sum(vol)|sum(int(quote_vol))|sum(int(close*1e4))|min|max)` 前 16 位，
  只覆盖 **6 个 key**（kline 1m/5m/15m/1h/1d + funding）；旧库那 4,579 条**不回填**（不伪造历史）。
  判据 = `内容指纹.py --domain crypto --no-write` 报 `same`。
- 日更：`--phase cryptonight` 现在是 **n0 事实层 / n1 日粒度入库 / n2 归档 / n3 质检 / n4 lake 维护**，
  n0/n1 **共用 `日更机械.crypto_night_days()`** 同一窗口。

## 2026-10-29 收官：11 张表 / 七步入库顺序 / 三个易错点

**业务层 v2 现在是 11 张表**：`kline` / `funding` / `open_interest` / `long_short` / `taker_ratio` /
`symbol_meta` / `import_log` / `fingerprint_log` / `metrics_5m` / **`daily_universe`**（B2 物化）/
**`funding_effective`**（B3 物化）；**6 张事实表（kline + 5）各带 `src`/`rebuildable`/`is_gap`/`src_diff`**
—— 四列口径取自台账 `_state\day_source.parquet`，**不许在业务层自己算第二份**。

🔴 **补/换某一天的数据 = 七步，缺一步就卡**（完整表 + 每步漏了会怎样 → `.agents\docs\加密域数据源与完整性.md` §37.2）：

```bash
① 加密日更.py   --raw-only --start <日> --end <日>              # 原始层（无锁）
② 加密事实层.py --plan --baseline-lake <基线库>                  # 期望清单 ← 最容易漏：漏了 --load-day 拒写
③ 加密事实层.py --from-raw --date <日>                          # 事实层 + 台账
④ 加密事实层.py --emit-day-source                               # 台账 day_source ← 漏了业务层三列写不进去
⑤ 加密事实层.py --emit-raw-fuller --baseline-lake <基线库>       # 正差账本（V7 点名）
⑥ 加密重建.py   --load-day <日> --baseline-lake <基线库>         # 业务层 v2
⑦ 加密质检.py --full  +  加密事实层.py --verify --against-lake    # 判据
```

⚠️ **三个易错点（都踩过）**：
1. **`funding` 的时间列叫 `funding_time`**，不是 `ts`（其他 5 张表才是 `ts`）—— 写 `WHERE ts=…` 直接报缺列。
2. **`--load-all --redo` = 「只重刷 v2」**（≈15 分钟，事实层不变），**不是「全量重建」**（从原始层重来，≈41 分钟起）—— 两者耗时差 3 倍，别拿它当"重建完了"的证据。
3. **`--from-raw` / `--load-day` 只接受已收线的 UTC 日**：当日会被显式剔除；`--date` 传今天 = 空转。
