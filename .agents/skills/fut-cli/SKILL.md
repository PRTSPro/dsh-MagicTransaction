---
name: 'fut-cli'
description: 'A-data 期货域(E:\A-data，ducklake_fut)驱动手册：国内 5+1 家交易所的 1 分钟/多周期 K 线落地与查询，夜盘归下一交易日的口径，1 万元档品种筛选，以及**期货回测**（装配器 → `strategy backtest --market fut` → 五件套）。本技能应在用户要求"跑期货日更/拉期货数据/期货数据更新了吗"、"查期货行情/查甲醇/查螺纹/查某合约"、"1 万元能做什么品种/期货保证金多少/这个品种做得起吗"、"期货主力合约是哪个/换月"、"跑期货回测/期货策略/甲醇螺纹回测/期货撮合/保证金够不够/强平"、"期货数据质检/fut 库"，或提到 期货日更.py、期货规则.py、期货质检.py、_futsrc.py、ducklake_fut、fut_kline、MA0.CZCE、trading_day、engine_fut、--market fut、--specs、fut_trend_ma、size_fraction 时使用。A 股数据与日更走 data-cli；加密走 crypto-cli；策略文件怎么写的规范走 strategy-dev/backtest-cli。'
---

# fut-cli —— 期货域驱动手册

> **口径正本**：`.agents\docs\期货域.md`（表结构/源事实/限制/坑/1 万元档结论）。
> 本文件 = **命令怎么跑 + 判据怎么读 + 出问题先看哪**。系统定位见总纲 §2 与 §2.1。

## 0. 三条铁律

1. **时间一律 Asia/Shanghai naive，且按 `trading_day` 聚合** —— **夜盘（21:00 起）属下一交易日**，
   跨零点那几根（00:00~02:30）与前一晚的 bar **同属一个交易日**。
   ⚠️ 按 `ts` 的自然日切 = 错一天 = 前视一天，而**行数/主键判据全绿**（F3 是本域唯一能兜住它的判据）。
2. **1 分钟历史分三段，免费 HTTP 源没有深历史**：主源（新浪）每次**固定 1023 根**——对已到期合约
   也止于最后交易日，是**架构性硬上限**（不是滚动窗口）；腾讯**没有**国内期货、东财 1 分钟只 1 交易日
   （`trends2` 最多 ≈9 个交易日）、交易所官网只有日级、通达信双协议皆死。
   ⇒ **2021 年前**只能靠 **Kaggle 数据集**（1 分钟，但**价格是归一化相对价，不是绝对价**，须先定复原口径）；
   **2022-08~2023-07** 可用 **Zenodo 500ms 绝对价集**（`zenodo.org` 本机 DNS 不解析 ⇒ **必须走代理**）；
   2024 以后靠新浪滚动累积。细节见 `.agents\docs\期货域.md` §2.0。
3. **不许猜参数**：保证金率来自期货公司当日页（带回落的缓存）；交易所参数（乘数/tick/费）
   只填**核过的**（`multiplier_src='spec:exchange'`），没核的走 `est:em` 反推并**显式标注**。
   费率未知 ⇒ 筛不出品种是**正确结果**，不是故障。

## 1. 任务路由

| 你要干的事 | 命令 |
|:--|:--|
| 日更（约 1.5 分钟 / 49 个合约 / 6 个周期） | `%PY% scripts\v2\落地\期货日更.py` |
| 先看计划不写库 | `… 期货日更.py --dry-run`（仍联网探数） |
| 只刷合约清单 + 主力映射 + 保证金表 | `… 期货日更.py --refresh-contracts` |
| 首次建库 / 把窗口内深历史一次拿全 | `… 期货日更.py --full` |
| 指定区间重取（补漏） | `… 期货日更.py --since 2026-10-08 --until 2026-10-13` |
| 指定品种/合约/周期 | `--varieties "MA,RB"` / `--contracts "MA2701.CZCE"` / `--freqs "1m,5m,1d"` |
| 机器接口 | 任一命令加 `--json`（末尾 envelope `schema=1`；退出码 0/1/2） |
| 质检（离线秒级） | `%PY% scripts\v2\质检\期货质检.py [--json]`；判据自证 `--self-test`（7 例负例） |
| 全链路状态 | `md_tools status` 第 **11** 节 `fut`（**只报不判**：夜盘/假期本就与 A 股节奏不同） |

⚠️ **逗号列表在 PowerShell 下必须加引号**（`--freqs "1m,5m,1d"`），否则 `1m,5m` 里的字母被当数值后缀吞掉。

## 2. 查数据（DuckDB，**只读**）

```python
import sys; sys.path.insert(0, r"E:\A-data\scripts\v2")
from lakedb import lake_attach
import duckdb
con = duckdb.connect()
con.execute("SET autoinstall_known_extensions=false; SET autoload_known_extensions=false")
lake_attach(con, "fut", ro=True, use=False)          # 表名带 fut_ 前缀
con.execute("select * from fut.fut_kline where symbol='MA2701.CZCE' and freq='1m' "
            "and trading_day=date '2026-10-13' order by ts").fetchall()
```
常用表：`fut.fut_kline`（K 线）、`fut.fut_variety`（**品种参数 + 1 万元档筛选结论**）、
`fut.fut_main`（每日主力/次主力）、`fut.fut_contract`（当日在册合约快照）、`fut.fut_import_log`（账本）。

## 3. 代码约定速查

| 项 | 形式 | 例 |
|:--|:--|:--|
| 真实合约 | `品种大写+4位月份.交易所` | `MA2701.CZCE`、`RB2701.SHFE`、`SC2701.INE` |
| 主力连续（派生，**不可直接交易**） | `<品种>0.交易所` | `MA0.CZCE` |
| 交易所后缀 | SHFE / DCE / CZCE / INE / CFFEX / GFEX | 与 A 股 `SH/SZ/BJ` **不重叠** |
| 策略 universe 语法 | `fut:<规范码>` | `fut:MA2701.CZCE` |
| bar 时间标签 | **该分钟的结束时刻** | 首根 `09:01`、末根 `15:00` |

## 4. 判据读法（`期货质检.py` F1~F8）

| 判据 | 看什么 | 红了怎么办 |
|:--|:--|:--|
| F1 表齐备 | 5 张表都有数据 | 跑一次日更 |
| F2 唯一键 | (symbol,freq,ts) 等无重复 | 查是否两源混写 |
| **F3 交易日归属** | 夜盘 bar 必须归**下一**交易日 | 看 `期货规则.Calendar.trading_day` 与日历水平线 |
| F4 量级/OHLC | 单合约单日行数上界 + OHLC 自洽 + 结算价不离群 | 大概率源侧脏数据混进来了（看账本 `note` 的 `drop:`） |
| F5 账本一致 | 账本 `rows` 与库内行数**逐日**相等 | 写库被中断：重跑该区间 |
| F6 主力自洽 | 主力属于同品种且持仓量最大 | 合约清单快照旧了：`--refresh-contracts` |
| F7 参数口径 | in_scope ⇒ 保证金合格；**公司保证金 ≥ 交易所保证金** | 费率口径可疑或参数页解析错 |
| F8 原始层 | `parquet_v2\raw\fut\` 有当日文件 | 看落地日志的 `[raw:fut]` 落盘行 |

`结论 PASS（FAIL 0 / WARN 0）` + `--self-test` 全过才算过；**`--self-test` 是"判据能红"的证明**。

## 5. 跑回测（2026-10-13 起可用，**一条命令**）

```powershell
cd E:\A-data\apps
%PY% -m strategy backtest --strategy strategy\examples\fut\fut_trend_ma.py --bars fut:1d `
      --start 20240101 --end 20261013 --capital 10000 --json
```
> ⚠️ **路径口径（2026-10-13 实测纠正）**：`-m strategy` 要求 **cwd = `E:\A-data\apps`**（`strategy`
> 包在这层），而策略路径必须写成 **`strategy\examples\fut\...`**（此前文档写的 `examples\fut\...`
> 会直接 `bad_args: 策略文件不存在`）。同理 `-m live` 也必须在 `apps` 下跑。
- `--bars "fut[:1m|5m|15m|30m|60m|1d]"`（缺省 1d）；策略 `CONFIG.universe` 写 `fut:<码>`。
- **五件套**落 `报告\回测\<策略名>\<run>\`；`--json` 给 `perf`/`window_perf`/`stats`/`benchmarks`/`funnel`。
- **状态三件套**（`--emit-state DIR`，2026-10-13 接续轮打通）：额外汇出 `trades.parquet` /
  `positions.parquet`（**交易日级**，每 `(trading_day, symbol)` 一行：手数/方向/今仓/保证金/浮盈）/
  `equity.parquet`（`trading_day, cash, equity, margin_used, unrealized`）。
  ⚠️ 引擎侧 `--market fut` 曾**接受该旗标却什么都不写**（静默忽略）—— 现在要么真写、要么报错；
  列契约与恒等式（**Σ浮盈 = 权益−现金**）见 `.agents\docs\期货域.md` §12。
- **`manage(ctx)` 两遍路径已打通**（2026-10-13 接续轮）：`apps\strategy\managed_fut.py` +
  `apps\strategy\examples\fut\fut_manage_demo.py`。ctx = `pos/held/ids/history/field/
  open(lots|frac)/close/target/roll`；**事件轴是交易日级**（空仓日也调，风控才有执行点）。
  🔴 **决策时刻一律用 `ctx.at`**（该交易日**末根 bar 时刻**）—— 期货收市时刻随品种与日/夜盘
  变化（15:00/23:00/次日 02:30）⇒ **没有固定 offset 可用**；纯日期决策被管线 fail-closed 拒跑。
  平仓走 `ctx.close()/target()`（带 `reduce_only`），**别手写裸反向决策**（会变成开反向仓）。
- 🔴 **换月看 `is_main`，不看 `in_universe`**（2026-10-13 第 5 轮真数据实测）：装配器把
  `in_universe` 定义为**主力∪次主力**（= 策略的"可交易集合"，语义未变），而真库换月当天旧主力
  **立刻降为次主力** ⇒ `in_universe` **仍为 True**（实测 PB 20261014）⇒ 引擎原规则「掉出
  `in_universe` 才平旧仓」**在真数据上一次都不触发**。现装配器额外输出 **`is_main`** 列
  （主力专属；连续码恒 TRUE），引擎按它判换月；**bars 缺该列 ⇒ 逐位回退旧口径**并在
  `fut.unmodeled` 提示。验证脚本 `scripts\v2\质检\期货换月对拍.py`（11 条判据；真库参数缺档时
  加 `--assume-specs` 走假设规格并**大声标注** —— 验机制不验成本）。口径见 docs §12.7。
- ⚠️ **`bars` 由 CLI 的 `--bars` 决定**，策略 `CONFIG["bars"]` 只作文档（不传就默认 `lake` ⇒ 报"要 fin_sql"）。

🔴 **三条会让人读错数的口径**（都实测踩过）：
1. **`size_fraction` = 保证金占权益比**（不是名义额占比！保证金率 ~9~15% ⇒ `0.95` ≈ **9.5 倍名义杠杆**，
   实测 1 万元撞 **10 次强平、−77%**）；1 万元下 `0.20`（=2000 元）又**一手都买不起**（单手保证金
   实测 C≈2400/SA≈2900/FG≈3600）⇒ 190 条决策全拒、0 成交。**1 万元下可行区间很窄。**
2. **`stats.decisions` 只数真决策**，`stats.holds` 是框架按 bar 落的显式无操作（两者之和 = 决策文件行数）。
   只看 `decisions` 而忘了 `holds` 会以为"决策凭空消失"。
3. **`equity` 是交易日级、按当日收盘计价**，行是 5 列 `(trading_day, 权益, 现金, 占用保证金, 浮盈)`
   —— 与 A 股/加密的列宽不同（产物层已按"取前两列"兼容）。

> **四道守卫（fail-closed，报错带出路）· 对拍脚本 · 因子层口径** ⇒ **`references\期货回测守卫与口径.md`**

## 6. 排障（先看这几条）

| 症状 | 先查 |
|:--|:--|
| `保证金表抓取失败` 但跑了 | **正常回落**：用缓存（日志会写缓存日期）——但要在报告里说清"用的是哪天的费率" |
| `保证金表解析为空` | 页面结构变了：`_futsrc.parse_jifco_margin` 的段头/备注解析（⚠️ 历史踩过 `合约?` 写成"可选约"⇒ 例外全静默丢失） |
| 某品种保证金异常低 | 备注里的**逐合约例外**没解析（近月合约更贵） |
| 库里某天少一批 bar | 账本 `note` 里的 `drop:`（不可能值/结算价坏/非交易日），以及日历是否覆盖该年 |
| 1 分钟只有几天 | **源硬限制**，不是故障；要长历史用 5m/60m/日线 |
| `trading_day` 看起来是"昨天" | 夜盘归属**正确**行为：`10-08 21:12` → `trading_day=10-09` |
