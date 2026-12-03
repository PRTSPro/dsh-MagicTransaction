---
name: live-cli
description: 'A-data 实盘统一手册（A 股信号台 apps\live + 加密实盘 apps\live_crypto + 服务器容器部署运维）。Use when 用户要求出今天的操作单/盘后信号、该买什么该卖什么、持仓/记成交、盘中看一眼/尾盘预演、信号准不准/复盘、doctor/守门不过、部署策略/上线/发版/换策略/回滚、实盘服务器状态/容器起来了吗、策略为什么没有信号/一直不开仓、容器 unhealthy/对账报错、币安 key 是哪个环境/代理/连不上服务器；或提到 python -m live、live signals、操作单.md、远端实盘.py、远端部署.py、docker compose、adata-crypto、ADATA_CRYPTO_MODE、intraday、magic、live_crypto、soak、mihomo。策略文件走 strategy-dev；回测走 backtest-cli；日更走 data-cli；池走 pool-cli。'

---

# A-data 实盘（live-cli）—— 信号台 · 加密实盘 · 容器部署

> **三条正本**：A 股 `apps\live\`（独立本地仓、永不推送，台账含个人交易记录）·
> 加密 `apps\live_crypto\`（在主仓）· 容器 `.agents\docs\实盘容器化.md`。
> 解释器 `E:\A-data\.venv\Scripts\python.exe`；A 股 CLI **必须在 `apps\` 下**跑（否则 `No module named live`）。
> envelope `schema=1` / 退出码 0-3 同 `.agents\docs\CLI接口规范.md`。

## 0. 五条铁律（跨 A 股与加密通用）

1. **信号 = 建议，持仓 = 事实，系统不自动下单**（A 股）。加密是**全自动**，但 `EXEC=off` 是默认安全态 ——
   不是 `on` 就绝不下单；开 `on` 前必须老板明确同意。
2. **台账是事实，持仓是派生**：A 股持仓由 `fills` 聚合、超卖当场拒；加密持仓由成交聚合、对账校验。
   没成交就别写，写了就等于说"我成交了"。
3. **守门 fail-closed**：A 股 `--date` > 库内水位 ⇒ rc=1 停手；加密对账非零异常 ⇒ H5 红、容器 unhealthy。
   **不许为了让检查变绿改判据** —— 先查是不是真故障。
4. **部署 = 改配置 + 重建镜像 + 传 + load + up + 验证**，五步缺一不可。
   只 `up -d` 不重建镜像 = 改的代码根本没进容器。
5. **红线**：不放宽任何判据/风控档（调严自由）；不动生产台账；不开 `EXEC=on` 除非老板表态。

## 1. 我要干哪件事（先看这里）

| 用户说什么 | 去哪 |
|:--|:--|
| 出操作单 / 盘中看 / 记成交 / 持仓 / 复盘 / 有没有信号 / doctor | §2 + **`references\A股信号台.md`**（21 子命令全表在 §1~§2） |
| 加密实盘是什么 / 用哪颗引擎 / 目标权重哪来 / 14 天判据 | §3 + **`references\加密实盘.md`** |
| **部署策略 / 发版 / 换策略 / 回滚** | §4 + **`references\容器化与远端.md`**（场景→命令表在 §1） |
| 服务器状态 / 容器 / 连不上 | §4 + `references\容器化与远端.md` §1 §5 |
| **策略为什么没有信号** / unhealthy / 对账红 | §5（决策树） |
| 实时通道 / 预演与正式不一致 / 其余 A 股故障 | **`references\实时通道与排障.md`** |

## 2. A 股信号台（最常用）

```bash
cd E:\A-data\apps
python -m live signals                      # 🔴 "有没有信号"只认这个（缺省只列有效，--all 才出历史）
python -m live run --all                    # 盘后出全部账本的操作单（判日更完成没，没完成停手）
python -m live run --strategy X --realtime  # 日更前预演（快照口径，正式仍以 17:30 后为准）
python -m live daily && python -m live sheet # 自动出单 + 跨账本合并动作清单
python -m live buy|sell --strategy X --code C --date D --price P --qty Q   # 回填成交
python -m live positions --strategy X [--json]
python -m live eval --strategy X [--backfill --days N]   # T+1 复盘
python -m live doctor --strategy X          # 上线前自检
```

产物 `data\reports\<账户>\<日期>\操作单.md`；台账 `data\live.duckdb`；
`market` / `news` / `signals` 是「一次给全」入口（**优先用它们别自己拼表**）；子命令 `-h` 均 rc=0。

## 3. 加密实盘（三颗引擎，别混）

| 引擎 | 口径 | 适用策略 |
|:--|:--|:--|
| `tick.py` | 日频**目标权重**（`{symbol: weight}` → 差额下单） | 日线调仓 |
| `intraday.py` | **5m 事件**（触发→下根开仓→止损/移动止盈/持有 N 根） | 事件策略（自带生命周期） |
| `magic.py` | **5m 目标权重**（每根 bar 算目标 → 与持仓比差额下单） | 多腿 / 目标权重策略 |

调度器按 `ADATA_CRYPTO_MODE`（**`daily` / `intraday` / `magic`**）分派，未知值本轮不跑并打日志
（`apps\live_core\scheduler.py`）。🔴 **多腿策略必须用 `magic`**：`intraday.load_spec()` 只认恐慌腿参数，
拿多腿策略喂它**不报错但只跑一条腿**（静默丢 2/3，2026-10-27 踩过）。
三条硬口径：**只吃已收盘 bar**（否则前视）· **cid 确定性派生**（重跑幂等）· **`intraday` 风控档 testnet-only**。
🔴 **执行以策略语义为第一标准（2026-12-03 老板令）**：数据陈旧 ⇒ `ADATA_MAGIC_STALE_POLICY=hold` 只**停新开仓 + 告警、不平仓**；
缺省 `expire`（非零目标超 24h 置 0）**不受影响**。持仓型策略才开 `hold`，回滚 = 删该 env。
止损口径随策略：`crypto_lsr_acd_4h` 用 **4h 收盘价**判止损（表内实现，无交易所挂单，最坏延迟一根 4h bar）。
目标权重优先链：env `ADATA_CRYPTO_TARGETS` > `<state>/targets.json` > 策略文件 > 空（只平仓）。
细节（模块分工 / 对账三项 / 14 天判据 / 风控档口径）→ `references\加密实盘.md`；语义对照表 → `.agents\docs\实盘容器化.md` §0.5。

## 4. 部署与运维（🔴 2026-12-03 起：本机一策略一容器 / 服务器只剩 ashare）

> 形态正本 → `.agents/docs/实盘容器化.md` §0。要点：**一个策略一个容器**；PID 1 = 决策进程（60s），
> 信号表刷新是容器内长驻子进程（900s）；**运行期不依赖 lake**（数据面 = 卷里 `market.duckdb`：
> 构建期 4.24MB 快照 + 交易所 API 增量，**多空比/持仓量只能回溯 30 天**）。

```bash
# 本机单容器（实例在 工作区\lsr4h容器_20261203\compose.v3.yml）
docker compose -f compose.v3.yml up -d          # 起（决策 + 刷新，一个容器）
docker compose -f compose.v3.yml exec crypto python -m live_crypto.selfcheck   # 14 项自检
docker exec <容器> python -m live_crypto.refresh_health                        # 刷新侧判据（进程/心跳/mtime）
docker compose -f compose.v3.yml exec crypto python -m live_crypto.magic --json --dry-run  # 单轮读数

# 服务器（只剩 ashare）
%PY% scripts\v2\远端实盘.py status          # 状态 + 版本 + 健康
%PY% scripts\v2\远端实盘.py deploy-strategy --file ... --apply   # 换策略（四道闸门）
%PY% scripts\v2\远端部署.py key-check --env testnet   # 核验币安 key（只读，绝不下单）
```

- `远端部署.py` = **铺路**（bootstrap 装公钥/加 docker 组/建目录、put、load、proxy-install）；
  `远端实盘.py` = **日常**（status/exec/run/logs/deploy/**deploy-strategy**/rollback/audit）。
- **换策略 = 一条命令**（2026-10-28）：策略文件放 `<state>/strategies/`，活跃指针
  `<state>/active_strategy.json`；解析优先级 **显式 > 指针 > env > 内置缺省**，指针坏了**不回落**。
  四道闸门 G1 契约 / G2 准入门（三条合格线）/ G3 周期硬门 / G4 窗口 parity（8 个 as-of 点）。
  细节 → `.agents\docs\实盘容器化.md` §10。
- 🔴 **凭据全在 User 级环境变量**（`ADATA_REMOTE_*` / `BINANCE_*` / `ADATA_CRYPTO_PROXY`）——
  **不要问用户要密码/IP**；明文台账 `_state\实盘凭据.md`（本地私有、永不进远端）。
- 🔴 容器必记（2026-12-03 新形态）：`ADATA_ROOT=/opt/adata` · **`ADATA_STATE_DIR=/state`（命名卷）** ·
  **不挂 lake**（数据面 = `/state/market.duckdb`）· `ADATA_CRYPTO_STRATEGY_PARAMS='{"signal_path":"/state/signal.parquet"}'`
  （**部署件 = 注册件原字节**，路径只在运行期注入，别再去改策略文件那一行）。
  ⚠️ 旧形态的 `LIVE_DATA=/state`（A 股台账）与 `ADATA_LAKE_ROOT=/data/lakes` 仍适用于**服务器 ashare 容器**。
- 部署五步、路径契约表与排障顺序 → `references\容器化与远端.md`

## 5. 「策略没有信号」决策树（按顺序，别跳）

| 步 | 看什么 | 判据 |
|:--|:--|:--|
| ⓪ 先跑自检 | `docker exec adata-crypto python -m live_crypto.selfcheck` | **C1~C11 全绿再谈信号**；C9 红 = 窗口不够（引擎 fail-closed 不交易），C8 红 = 持仓掉出白名单（平不掉），**C11 黄/红 = 连续空决策点 35/73**（**1 点 = 策略的信号栅格**：R5E = 4h/点，执行 bar 只是盯市栅格；2026-11-10 改口径，黄不改 rc；先看叙述里的「点宽 … 来源」）。**起点也看来源**：轮明细 2026-11-13 起留 **2000 轮 ≈125 点 ≥ 红线 73**（此前只 500 轮 ≈31 点）⇒ 超窗部分仍由「水位 `magic_last_action.json` / 台账 `orders.max(intent_ts)`（下界）」补齐（2026-11-12 修观窗盲区，阈值没动） |
| ① 在跑吗 | `docker logs --tail 20 adata-crypto \| grep -v 已处理` | 有 `=== <策略> 5m · bar <时间> ===` = 真在处理 bar |
| ② 行情到位吗 | 同上 | `行情 40 只 · 39960 根（错误 0）` |
| ③ bar 推进吗 | `cat /srv/adata/state/crypto/magic_last_bar`（magic）/ `intraday_last_bar`（intraday） | 每 5 分钟前进 |
| ④ 条件满足吗 | 查**历史触发频率**（不是"今天有没有"） | 稀疏策略 2 小时 0 目标**很正常**（实测概率 → `references\加密实盘.md` §9） |
| ⑤ 被挡了吗 | 日志 `下单 {...}` 里的 **`rejected_codes`**（2026-10-31 起直接给原因码）/ 台账 `risk_events` / `<state>/liquidity.json` | 有目标但 `rejected>0` ⇒ 风控（**白名单口最常**：`R_SYMBOL`）；`DAILY_LOSS_HALT` 若 `equity==equity_cap 且 day_start>cap` = **假急停**（见陷阱集「权益有两个口径」） |
| ⑥ 对账红吗 | `cat /srv/adata/state/crypto/reconcile.json` | `zero_anomaly:false` 会拖垮 H5；`engine` 字段应等于当前引擎 |

🔴 **不要用"别的策略每天都有信号"推断这个坏了** —— 先算它自己的历史触发频率。
🔴 **magic 的窗口来自 `<state>/magic_work/bars_cache.parquet`**（21 天滚动，≥60 个 4h 桶），
**不再等于 `--limit`**；冷启动/缓存坏了会 **fail-closed 不交易**（日志 `bars 缓存/行情不可用`），
用 `python -m apps.live_crypto.bars_cache stats` 看覆盖。

**容器 unhealthy / 连不上**：`health --role <r>` 看 **H1~H6** 哪条红（H6 = 业务面可查且非空）；
连不上按 `references\容器化与远端.md` §5 排障顺序（status → logs → health → 路径 → 内存）。

## 6. 分工边界

- **日更/行情/指标** → `data-cli`（实盘只读 lake，不写库）；**策略文件** → `strategy-dev`；
  **回测** → `backtest-cli`；**池** → `pool-cli`；**免费源协议** → `free-source-data`；
  **知识库/投研证据** → `investment-desk`。
- A 股测试总入口 `apps\live\tests\run_all.py [--full]`（2026-10-30 实测 **47 例** = 快档 37 + `--full` 10；
  用例清单 = 该文件 `main()` 里的 `fast` / `full_cases` 两个列表，数会随批次增长，别抄数字）；改代码后必须跑。
  落地层另有 `落地回归` 的 **RT-SNAP-01**（快照通道判据）。细节 → `references\A股信号台.md` §6。
