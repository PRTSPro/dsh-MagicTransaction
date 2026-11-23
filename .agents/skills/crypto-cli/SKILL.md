---
name: crypto-cli
description: 'A-data 加密域(E:\A-data，ducklake_crypto_v2)CLI 驱动手册。Use when 用户要求"更新加密数据/拉币圈数据/加密日更"、"查加密行情/查 BTC/查 ETH/K线"、"加密市场总览/资金费率/年化/持仓量/多空比/主动买卖"、"跑加密回测/加密策略/做空/杠杆/永续/强平"、"加密数据状态/新鲜度"、"加密质检/补某一天加密数据"，或提到 md_tools crypto、加密日更.py、加密事实层.py、加密重建.py、加密质检.py、--market crypto、资金费率、标记价、维持保证金时使用。⚠️ 加密是 UTC naive 的独立域，与 A 股 Asia/Shanghai 交易日正交，两边日期与口径不可互算。A 股行情与日更走 data-cli；A 股回测规范走 backtest-cli；策略文件开发走 strategy-dev。'
---

# A-data 加密域 CLI 驱动手册

> **现状/口径正本** → `.agents\docs\加密域数据源与完整性.md`（**§37 = 三层落点 + 七步入库顺序，动任何一层前先读**）。
> 表结构/源协议/口径层/引擎 → `references\表结构与引擎口径.md`（**改代码前必读**）｜「像 bug 其实不是」·补拉·原始层·静态站 → `references\质检与运维.md`｜换库与收官读数（**日期编年**）→ `references\变更与口径.md`｜策略/回测口径 → `references\策略研发与回测口径.md`。
> 契约/退出码 → `.agents\docs\CLI接口规范.md`；日更位置 = `data-cli` 的 `references\日更十步.md` **⑥b 步**（与 A 股链路零依赖）。
> 🔴 **在役库 = `ducklake_crypto_v2`（键仍是 `crypto`）**：`crypto status` **首行打印"读库 = <目录名>"** —— 切库/读错库先看这一行。

## 0. 铁律（违反必翻车）

1. **加密必须走代理**：直连对 Binance/OKX **全部超时且 DNS 被污染**（实测 `www.okx.com → 169.254.0.2`）。落地脚本已显式注入 Clash（`ADATA_CRYPTO_PROXY`，缺省 `http://127.0.0.1:7897`；设 `direct` 强制直连）。**报错先查代理**，别怀疑 token —— 加密源**不需要任何 key**。
2. **时间是 UTC naive，日频 = UTC 日**，与 A 股 `Asia/Shanghai` 交易日**正交**，两边日期**不可互算**。
3. **资金费 per-8h 小数**（`0.0001` = 0.01%），年化 = rate × 3 × 365。⚠️ **周期不都是 8h**：Binance 高波动期会把部分合约调成 **4h**（实测 20 只里 3 只是 `[0,4,8,12,16,20]`）⇒ **要准确必须用 `--funding` 真实费率表**；`--funding-rate` 假设 8h，对 4h 合约**少收一半**。
4. **持仓量/多空比/主动买卖量交易所只留最近 30 天** —— 更早要不到、**不是缺口**（`--full` 无意义）；窗口起点不能正好 30 天前（实测 `-30` 被拒 `code=-1130`、`-29` 可以）。
5. **逗号列表必须加引号**：`--freqs "1m,1d"`（PowerShell 把 `1d` 当数值后缀吃掉 ⇒ 实收 `1m,1`）。
6. **写 DuckLake 禁用 `executemany`**：4320 行实测 **157 秒**且可能静默不落库；批量 `INSERT ... SELECT` 0.04 秒。落地脚本已用后者 + **写后读回核对**。
7. **退出码是成败判据**（0/1/2/3）；**禁止 `| tail` 收尾**（吞退出码）。

## 1. 机器接口（与 A 股同源）

```bash
%PY% = E:\A-data\.venv\Scripts\python.exe
$MD  = E:\A-data\scripts\md_tools\target\release\md_tools.exe
$ST  = E:\A-data\scripts\md_tools\target\release\strategy.exe
```
统一入口等价（薄壳，参数透传）：`%PY% scripts\v2\adata.py land 加密日更` / `… qc 加密质检`。全部支持 `--json` → **envelope schema=1 走 stdout**（人读日志走 stderr）；子命令级 `--help` 退 0；未知参数 fail fast（rc=2）。

| 命令 | 作用 | data 关键字段 |
|:--|:--|:--|
| `$MD crypto status` | 各表水位/规模（**只读、不联网**） | `sections[{name,status,rows,latest,lag_hours,symbols_total,symbols_fresh,median_lag_hours,p90_lag_hours,watermark}]`、`stale` |
| `$MD crypto query` | 导出数据集（`--dataset kline\|funding`） | `dataset,symbol,freq,rows,min_ts,max_ts,out`（**`--json` 须配 `--out`**） |
| `$MD crypto overview` | 辅助面板（最新价/24h/资金费+年化/持仓量/多空比/主动买占比） | `as_of`、`symbols[{…}]` |
| `$MD crypto funding-validity` | 资金费**行有效性**（与引擎 `load_funding` 同一函数，B3 对拍出口） | `funding,rows_read,valid,invalid,invalid_by_reason,rows_missing,reason_codes`（**顶层 `--help` 未列，但它存在**，见 `crypto.rs`） |
| `$MD status` | 全链路新鲜度；**`crypto` 节只报不判** | `summary{stale,missing,busy}` |
| `$ST backtest --market crypto` | 加密回测 | `perf{annual_days:365}`、`stats`、`crypto{funding_paid,liquidations,…}` |

- 🔴 **水位口径（2026-10-28 改，技术债 19）**：水位 = **逐标的**最后 ts 的 `中位落后(h)`/`p90` + `新鲜/总`（距水位 ≤6h，与 C7 同口径）；判据 = **中位落后 > `--cadence-hours`（缺省 26h）⇒ stale**。`latest`/`lag_hours` 只作参考（全库 `max(ts)` 会被少数领先标的刷成"新鲜"——实测 529 只里 8 只新鲜也叫"最新"）→ 字段全表 `references\表结构与引擎口径.md` §10.6。
- ⚠️ **两条"像 bug 其实不是"**：标的符号**含 CJK 正常**（528 只里 5 个 `牛来USDT`/`哈基米USDT` 等 meme 名，2026-10-30 实测）；统计类端点**每标的单独请求**（525 只×3 集 >240s ⇒ 补拉预算 900s、跑不完续）→ `references\质检与运维.md` §1~§2。
- 🔴 **落后的起算点（2026-11-06 修）**：`ts` 是**开盘**标记 ⇒ **`1d` 从「覆盖结束」（ts+24h）起算**（先前按 ts 算，日线 `now−ts` 恒 24~32h ⇒ 结构上永远 stale，老板："crypto 从没有 ok 过"）；1m/1h 等日内档仍按 `ts`（**读数不变**），4h/8h 仍按 `ts`（**已知残差**：最多少报一个桶长）→ 正本 `.agents\docs\加密域数据源与完整性.md` §35.6。
- 🔴 **显式清单字符集窄于真实符号集**（DEF-20261016-06）：`crypto:<符号串>` 只允许 `[A-Z0-9]{2,20}` ⇒ 含 CJK 的清单会被**整段拒跑**（引擎点名是哪一个）；全池写 **`crypto:ALL`**。

## 2. 日更（⑥b 步）

```bash
%PY% E:\A-data\scripts\v2\落地\加密日更.py            # 补最近 3 个 UTC 日缺口（幂等，可重跑）
%PY% ...\加密日更.py --dry-run                        # 只报计划，不联网不写库
%PY% ...\加密日更.py --symbols "BTCUSDT,ETHUSDT" --freqs "1m,1h,1d" --datasets "kline,funding"
%PY% ...\加密日更.py --start 2026-09-01 --end 2026-10-02   # 区间补；--full = 全历史（统计类受 30 天限制）
%PY% ...\加密日更.py --raw-only …  /  --from-raw …    # 两阶段：①无锁取数落层 ②单写者回放入库
%PY% ...\加密日更.py --source vision --symbols all --freqs "5m" --start 2023-01 --end 2026-09  # 静态站（不占 weight）
%PY% ...\加密日更.py --purge-zero-tails --symbols "…" # 清已入库的退市零量尾巴（幂等，可先 --dry-run）
```

- 🔴 **节奏（2026-10-31 老板令，**覆盖** 2026-10-20 的"每小时只落原始层"）**：加密日更 = **每天一次集中批处理**
  `--phase cryptobatch`（**十一步**：整日全档取数 → **b0b 注册表刷新（exchangeInfo → `symbol_meta` 写库；2026-11-18 加，`DEF-20261117-01`）→ b0c/b0d 真值元数据（杠杆档位+下单过滤器 / 维持保证金档位；2026-11-18 加，`DEF-20261110-87`）** → 原始层 → 事实层 → 期望清单 → day_source → 业务层 → 归档/覆盖自愈/事实层自愈/质检/维护）。
🔴 **2026-11-19 拆相位**：`b5`（归档源 metrics）/ `b5b`（funding+mark_price）/ `b6`（覆盖自愈）**已搬出 `cryptobatch`**，改由 `--phase cryptoarchive`（14:00，任务 `crypto-archive-1400`）单独跑 —— 08:30 主链 p95 8,933.3s / 9,000s = 99.3% 装不下（判据 ⑬y-1~⑬y-4；`--phase-carriers` 查实况）。
  **`--phase crypto` 已改成同一批处理的"带闸入口"**：计划任务（现为 11:15 / 15:15 两次）唤醒，`crypto_batch_gate()` **四道判据**（北京 ≥08:15 + 库里该日不齐 + 今日未试满 6 次 + **b5 积压**）⇒ 关闸时 **0 步 / rc=0**。
  🆕 **库齐但 b5（归档源）还有待办 ⇒ 只跑 `b5+b8` 补跑通道**（`CRYPTO_B5_MAX_TRY=2`，**不烧** `attempts`；不重跑 b0/b1/b4）。
  起因（DEF-20261105-01，2026-11-05）：旧闸只问"该日 kline 齐不齐"，b5 的 `deferred` 没有任何判据接手（11-04 实测 107 个单元被两条重试双双跳过）；待办量由 `落地\加密归档源.py --dry-run --json` 的 `plan_units` 实测（只读、不联网）。自检 = `日更机械.py --self-test` ⑬n/⑬p/⑬q 组。
  旧口径（每小时 c1 只取 2 档 + `--budget 400`）**已废**：实测覆盖率靠运气（10-28 齐 522 / **10-29 只有 155~216** / **10-30 只有 200~215**）。
  旧 `--phase cryptonight`（n0~n4）保留作**手动补跑/夜间兜底**、**无 cron 载体**（`DEF-20261110-89`：登记在 `日更机械.py::PHASE_CARRIERS`，实况查 `日更机械.py --phase-carriers`）；判据 = `日更机械.py --self-test` ⑬b/⑬i/⑬i'/⑬w/⑬y（相位齐备 + 日=UTC 昨天 + 载体对账 + b5/b5b/b6 的相位归属）。
- 🔴 **大规模回补先选通道**：**`--source vision`**（`data.binance.vision` CDN 静态文件、**不占 API weight**）= 1.52 亿行 34 分钟；REST 1 路 = 11.3 小时。两阶段仍是 **API 通道**唯一并行姿势（`--raw-only` 无锁切片并行 / `--from-raw` 单写者回放）。⚠️ **长跑安全并发 = 1 路，≥4 路实测 HTTP 418 封 IP**（短时 bench 8 路 18.7s ≠ 长跑能力）；两阶段的 `--start/--end/--freqs/--datasets` 尽量一致（`--from-raw` 现按每标的 cover 自动切窗，缺段显式报 `raw_missing`）→ `references\质检与运维.md` §3b~§3e + docs §18。
- 缺省 **10 只**主流 USDT 永续；`--symbols all` = **528 只**（`symbol_meta` 可交易集；⚠️ kline 另有 1 只未进 meta ⇒ 逐标的判据报 529）。**缺省 8 档 `1m,5m,15m,30m,1h,4h,8h,1d`**（不进缺省集 = 静默停更）；幂等靠 `import_log`（`ok` 跳过 / `fail` 重做 / **当日 UTC 永远重做** = tail-refresh）；收尾自动 `notify_backup()`。
- 🔴 **funding「有行但标记价无效」= 引擎眼里的缺漏**（引擎按 `mark_price` 算费，无效即**丢行** ⇒ 成本静默按 0 计）。判据 = 质检 **C10**，红了跑 `%PY% scripts\v2\落地\加密归档源.py --datasets mark_price`（只补无效值）→ docs §20。
- **funding 全史深拉** = `--funding-backfill`（归档路径已到天花板，实测逐月待办 0）；预算饿死已由 `--budget-per-dataset` 修 → `references\质检与运维.md` §3f + docs §27。

## 3. 查询与面板

```bash
$MD crypto status                                    # 人读表：各表行数/最新/滞后（kline 逐 freq 报）
$MD crypto overview [--symbols "BTCUSDT,ETHUSDT"] [--json]   # 市场总览（纯只读、不联网）
$MD crypto query --symbol BTCUSDT --freq 1m --start 2026-10-01 --end 2026-10-01 --out bars.parquet
$MD crypto query --dataset funding --symbol ETHUSDT --out funding.parquet   # 资金费（回测用）
```
`--end` 语义 = **含当日**（`ts < end + 1 天`）；`--out` 只支持 `.parquet`/`.csv`；面板 `--` = **库内无该项**（非 0）。

## 4. 加密回测

> 🔴 **先读** `references\策略研发与回测口径.md`：绩效口径（逐日盯市 / 并发真限制 / 波动拖累）、契约坑（signal −1 做空、禁 `import`、`vol` vs `volume`）、三层验收与「时间错开」判据；**成本/尺寸/杠杆/退市零量的速查表在它的 §6**。

**策略层直跑（推荐）**：`CONFIG.bars="crypto:1h"` + `universe=["crypto:BTCUSDT,ETHUSDT"]`，`freq` 配 `60min`（粒度映射与 fail-closed → `references\表结构与引擎口径.md` §8）。手搓 decisions：`$ST backtest --market crypto --bars bars.parquet --decisions dec.parquet --leverage 10`。

**资金费三选一**（`--funding` 优先；表列契约**不可改名** `symbol,funding_time,funding_rate,mark_price`）：先用 `$MD crypto query --dataset funding --symbol BTCUSDT --out f.parquet` 导出，再 `--funding f.parquet`（① 推荐）/ `--funding-rate 0.0001`（② 缺省兜底）/ `--no-funding`（③ 只测价格）。⚠️ 缺表标的**拒单**、表未覆盖区间（头/尾缺 >24h）**拒跑**（否则静默按 0 计，实测年化稀释 3.53×）；`crypto.funding_mode` = `real`/`fixed`/`off` —— **年化含义随口径变**，比两次回测前先看它（→ §7）。

- **决策语义 = 目标方向协议**：`buy` = 目标「持多」（无仓→开多/持多→加多/持空→平空）、`sell` = 目标「持空」。⚠️ **与 A 股的 `sell`（减多头）不同**。`reduce_only` = manage `ctx.close()` 的平仓位，引擎只允许平反向持仓（无此位时陈旧平仓单会变**反向开仓**：实测真实 run 125 笔成交全是 buy）→ §8。
- **成本假设决定结论**：**缺省（`g2`，2026-11-10 起）= 开 taker / 平 taker** / 两侧各 5bp 滑点（实盘 `executor.py` 只下 MARKET + reduceOnly ⇒ 平仓 100% taker）；实盘要显式选 `pl["exit_fill"]`/`pl["liq_fee_rate"]`/`pl["liq_forfeit_margin"]`（强平一律 taker）。实测（5m 1337 笔）平仓 maker→taker ⇒ **−3.02pp**、滑点关掉 ⇒ **+10.98pp** → §15。⚠️ 平仓 `maker` 只在"复现 `g1` 旧口径 / 敏感性对照"时显式传，**不当主口径**（老板 2026-11-13 拍板）。
- **尺寸**：`frac` = 可用现金比例（**作保证金**，仓位 = 保证金×杠杆/价）、`qty` = 数量；⚠️ `frac=1.0` **仍会被拒**（用 0.99）、杠杆 `[1,125]` 越界 fail-closed；契约 v7 另支持 `weight`（名义额/权益，优先）/`leverage`/`close_frac` → §16。🔴 旧 `frac` 的高读数含「按 ts_code 字母序先到先得」的集中度伪影（实测单笔 52% 权益 vs 设计 ~5%），**别为读数好看退回 `frac`**。
- 年化 **365**；`--emit-state` 单开 `state_crypto`（`size` DOUBLE + `direction`，A 股是 `qty BIGINT`/恒多头）；持仓行 > 200 万即 bad_args。

## 5. 质检与运维

```bash
%PY% E:\A-data\scripts\v2\质检\加密质检.py            # 离线 C1~C17（2026-10-30 实测 316.6s，C2 唯一键占 251.7s；C17 为后加档、耗时未重测）
%PY% ...\加密质检.py --full                           # C15 硬档：逐日真 count(*) 对事实层（分钟级）
%PY% ...\加密质检.py --online --funding-xcheck 2       # 加源站抽样对拍（需代理；C8 是"缺条"的判据）
$MD lake-maintain --key crypto                        # 过期快照 + 无引用数据文件；$MD backup anchor = 数据层锚点
```
- 已挂门禁「加密域质检」域（域清单 → `.agents\docs\门禁域清单与演进.md`）；`--json` → `{verdict,notes,checks,failed}`，**FAIL → rc=1**。稳态 **FAIL 0 / WARN 6 / SKIP 1**（SKIP = C8 需 `--online`，**离线通过 ≠ 全验通过**）；逐条判读 → `references\质检与运维.md` §5。
- 🔴 **C3 拆两桶**：**从未尝试**（账本无据 ⇒ 覆盖问题）vs **取了但缺**（账本 ok 却缺 ⇒ 丢条问题）—— 任一非空**仍判 FAIL**（口径未放宽）；另加「缺口收敛」：整天缺失数**不降反升 ⇒ 判红**（基线 `_state\质检\加密C3缺口基线.json`，`--no-baseline` 跳过）。**C3 存量 13,055 缺口已 accepted**（架构限制，判据不放宽）。**C9 周期契约**：`加密日更.DEFAULT_FREQS` 与 `BARS_PER_DAY` **键集必须全等**（现 8 档）。
- 🔴 **标的池过滤（D4）**：`symbol_meta` 只落「可交易 ∩ 请求」—— 非加密(`TRADIFI_*`)/非永续/非 USDT/退市停牌不进轮转，**历史数据一行不删**；`--symbols all` 会打印分类计数（实测 可交易 525/927）→ docs §8。
- 🔴 **C4 只判结构、缺条靠 C8**：FAIL 仅限「间隔众数 ∉ {1,2,4,8}h / 非整小时 / 非整分秒」；周期切换残留、次数异常日、`>24h` 空洞只记 WARN（源站全史对拍证明是交易所行为）。
- 🔴 **备份不含业务层**（2026-10-17 老板令；`backup.rs::EXCLUDE_PREFIXES` 含 `ducklake_crypto_v2`）⇒ 恢复 = 回拷 + 重建业务层 → `.agents\docs\备份体系.md` §9.1。

## 6. 补/换某一天 = 七步（缺一步就卡）

每步漏了会怎样 → `.agents\docs\加密域数据源与完整性.md` §37.2；台账落点与四列口径 → 同节 §37.1。

```bash
① 加密日更.py   --raw-only --start <日> --end <日>              # 原始层（无锁）
② 加密事实层.py --plan --baseline-lake <基线库>                  # 期望清单 ← 漏了 --load-day 拒写
③ 加密事实层.py --from-raw --date <日>                          # 事实层 + 台账
④ 加密事实层.py --emit-day-source                               # 台账 day_source ← 漏了业务层三列写不进去
⑤ 加密事实层.py --emit-raw-fuller --baseline-lake <基线库>       # 正差账本（V7 点名）
⑥ 加密重建.py   --load-day <日> --baseline-lake <基线库>         # 业务层 v2
⑦ 加密质检.py --full  +  加密事实层.py --verify --against-lake    # 判据
```
- **台账真身 = `D:\A-data\fact\crypto\` 的 `_state\` 子目录里、文件名 `day_source.parquet`**（`src`/`rebuildable`/`is_gap` 的**唯一真源**，**不许另立第二份**）。⚠️ 仓库根目录的 `_state\` 下**没有**这份文件（那里只有 `leverage_rules`/`mmr_tiers`/`tmp` 等）—— 别按相对路径找（2026-10-30 实测）。
- 补数四坑（`--symbols` 切片曾把一天 527 只压成 2 只 / 1m 单天吃 19.4 GB 要分批 ≤130 只 / 切片被 `raw_short` 压掉 / 补完原始层**必重做事实层**）→ `references\变更与口径.md` §3。

## 7. 三个易错点（都踩过）

1. **`funding` 的时间列叫 `funding_time`**，不是 `ts`（其余 5 张事实表才是 `ts`）—— 写 `WHERE ts=…` 直接报缺列。
2. **`加密重建.py --load-all --redo` = 「只重刷 v2」**（≈15 分钟，事实层不变），**不是「全量重建」**（从原始层重来，≈41 分钟起）—— 耗时差 3 倍，别拿它当"重建完了"的证据。
3. **`--from-raw` / `--load-day` 只接受已收线的 UTC 日**：当日会被显式剔除；`--date` 传今天 = 空转。
