---
name: fut-cli
description: 'A-data 期货域(E:\A-data，ducklake_fut)驱动手册：1 分钟/多周期 K 线落地与查询、夜盘归下一交易日、1 万元档品种筛选、期货回测。Use when 用户要求"跑期货日更/拉期货数据/期货数据更新了吗"、"查期货行情/查甲醇/查螺纹/查某合约"、"1 万元能做什么品种/期货保证金多少/这个品种做得起吗"、"期货主力合约是哪个/换月"、"跑期货回测/期货策略/期货撮合/保证金够不够/强平"、"期货数据质检/fut 库"，或提到 期货日更.py、期货规则.py、期货质检.py、_futsrc.py、fut_kline、MA0.CZCE、trading_day、engine_fut、--market fut 时使用。A 股走 data-cli；加密走 crypto-cli；策略文件规范走 strategy-dev。'
---

# fut-cli —— 期货域驱动手册

> **口径正本**：`.agents\docs\期货域.md`（表结构/源事实/限制/坑/1 万元档结论）；系统定位 → `.agents\docs\投资系统总纲.md` §2 与 §2.1。
> 本文件 = **命令怎么跑 + 判据怎么读 + 出问题先看哪**；回测守卫与对拍脚本 → `references\期货回测守卫与口径.md`。

## 0. 三条铁律

1. **时间一律 Asia/Shanghai naive，且按 `trading_day` 聚合** —— **夜盘（21:00 起）属下一交易日**，跨零点那几根（00:00~02:30）与前一晚的 bar **同属一个交易日**。⚠️ 按 `ts` 的自然日切 = 错一天 = 前视一天，而**行数/主键判据全绿**（F3 是本域唯一能兜住它的判据）。
2. **1 分钟历史分三段，免费 HTTP 源没有深历史**：主源（新浪）每次**固定 1023 根**——对已到期合约也止于最后交易日，是**架构性硬上限**（不是滚动窗口）；腾讯**没有**国内期货、东财 1 分钟只 1 交易日（`trends2` 最多 ≈9 个交易日）、交易所官网只有日级、通达信双协议皆死。⇒ **2021 年前**只能靠 **Kaggle 数据集**（1 分钟，价格是**归一化相对价**，须先定复原口径）；**2022-08~2023-07** 可用 **Zenodo 500ms 绝对价集**（`zenodo.org` 本机 DNS 不解析 ⇒ **必须走代理**）；2024 以后靠新浪滚动累积 → 细节 `.agents\docs\期货域.md` §2.0。
3. **不许猜参数**：保证金率来自期货公司当日页（带回落的缓存）；交易所参数（乘数/tick/费）只填**核过的**（`multiplier_src='spec:exchange'`），没核的走 `est:em` 反推并**显式标注**。费率未知 ⇒ 筛不出品种是**正确结果**，不是故障。

## 1. 任务路由

| 你要干的事 | 命令 |
|:--|:--|
| 日更（在册合约 × 6 个周期；`--dry-run` 先看计划） | `%PY% scripts\v2\落地\期货日更.py` |
| 先看计划不写库 | `… 期货日更.py --dry-run`（仍联网探数） |
| 只刷合约清单 + 主力映射 + 保证金表 | `… 期货日更.py --refresh-contracts` |
| 首次建库 / 把窗口内深历史一次拿全 | `… 期货日更.py --full` |
| 指定区间重取（补漏） | `… 期货日更.py --since 2026-10-08 --until 2026-10-13` |
| 存量修 `fut_main.prev_symbol/switched`（幂等） | `… 期货日更.py --heal-main` |
| 指定品种/合约/周期 | `--varieties "MA,RB"` / `--contracts "MA2701.CZCE"` / `--freqs "1m,5m,1d"` |
| 机器接口 | 任一命令加 `--json`（envelope `schema=1`；退出码 0/1/2） |
| 质检（离线秒级） | `%PY% scripts\v2\质检\期货质检.py [--json]`；判据自证 `--self-test`（负例动态打印，别写死例数） |
| 全链路状态 | `md_tools status` 的 `fut` 节（**只报不判**：夜盘/假期本就与 A 股节奏不同） |

统一入口等价（薄壳，参数透传）：`%PY% scripts\v2\adata.py land 期货日更` / `… qc 期货质检`。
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
**6 张表** = 5 张业务表 + 1 张证据表（2026-10-26 新增）：
`fut.fut_kline`（K 线）· `fut.fut_variety`（**品种参数 + 1 万元档筛选结论**）· `fut.fut_main`（每日主力/次主力）·
`fut.fut_contract`（当日在册合约快照）· `fut.fut_import_log`（账本）· **`fut.fut_oi_daily`（逐日逐合约持仓量，给 F6 提供"同日"证据；
`fut_contract` 只有单份快照，回核历史日必然跨日 ⇒ 假红，见 DEF-20261026-01）**。
⚠️ F1 门禁**仍只判那 5 张业务表**（`fut_oi_daily` 缺席不会让 F1 红，但会让 F6 少一路证据）。

## 3. 代码约定速查

| 项 | 形式 | 例 |
|:--|:--|:--|
| 真实合约 | `品种大写+4位月份.交易所` | `MA2701.CZCE`、`RB2701.SHFE`、`SC2701.INE` |
| 主力连续（派生，**不可直接交易**） | `<品种>0.交易所` | `MA0.CZCE` |
| 交易所后缀 | SHFE / DCE / CZCE / INE / CFFEX / GFEX | 与 A 股 `SH/SZ/BJ` **不重叠** |
| 策略 universe 语法 | `fut:<规范码>` | `fut:MA2701.CZCE` |
| bar 时间标签 | **该分钟的结束时刻** | 首根 `09:01`、末根 `15:00` |

## 4. 判据读法（`期货质检.py` F1~F9，**已挂门禁「期货域质检」域**）

| 判据 | 看什么 | 红了怎么办 |
|:--|:--|:--|
| F1 表齐备 | 5 张业务表都有数据 | 跑一次日更 |
| F2 唯一键 | (symbol,freq,ts) 等无重复 | 查是否两源混写 |
| **F3 交易日归属** | 夜盘 bar 必须归**下一**交易日 | 看 `期货规则.Calendar.trading_day` 与日历水平线 |
| F4 量级/OHLC | 单合约单日行数上界 + OHLC 自洽 + 结算价不离群 | 大概率源侧脏数据（看账本 `note` 的 `drop:`） |
| F5 账本一致 | 账本 `rows` 与库内行数**逐日**相等 | 写库被中断：重跑该区间 |
| F6 主力自洽 | 主力属于同品种且持仓量最大（证据链 `fut_oi_daily` → 当日 kline → 同日快照；三级都无 ⇒ WARN 报数，**绝不拿跨日证据判红**） | 合约清单快照旧了：`--refresh-contracts` |
| F7 参数口径 | in_scope ⇒ 保证金合格；**公司保证金 ≥ 交易所保证金**；未核参数的品种数如实报 WARN | 费率口径可疑或参数页解析错 |
| F8 原始层 | `D:\A-data\raw\fut\` 有当日文件（**不是** `parquet_v2\raw`）；落后超容差只记 WARN | 看落地日志的 `[raw:fut]` 落盘行 |
| F9 口径对拍 | 金标必须与 Python oracle 的**内存重算逐例一致**（防"金标被手改/过期"） | 跑 `%PY% scripts\v2\质检\期货口径对拍.py --check` |

`结论 PASS（FAIL 0 / WARN 0）` + `--self-test` 全过才算过；**`--self-test` 是"判据能红"的证明**。

## 5. 跑回测（一条命令）

```powershell
cd E:\A-data\apps
%PY% -m strategy backtest --strategy strategy\examples\fut\fut_trend_ma.py --bars fut:1d `
      --start 20240101 --end 20261013 --capital 10000 --json
```
> ⚠️ **路径口径（实测纠正）**：`-m strategy` 要求 **cwd = `E:\A-data\apps`**（`strategy` 包在这层），策略路径必须写
> `strategy\examples\fut\...`（写 `examples\fut\...` 会直接 `bad_args: 策略文件不存在`）。同理 `-m live` 也必须在 `apps` 下跑。
- `--bars "fut[:1m|5m|15m|30m|60m|1d]"`（缺省 1d）；策略 `CONFIG.universe` 写 `fut:<码>`。**五件套**落 `报告\回测\<策略名>\<run>\`；`--json` 给 `perf`/`window_perf`/`stats`/`benchmarks`/`funnel`。
- **状态三件套**（`--emit-state DIR`）：`trades/positions/equity.parquet`（**交易日级**；恒等式与列契约 → `.agents\docs\期货域.md` §12）。
- **`manage(ctx)`**（`managed_fut.py`）：**决策时刻一律用 `ctx.at`**（末根 bar，无固定 offset）；平仓走 `ctx.close()/target()`（带 `reduce_only`），**别手写裸反向决策**；事件轴 = 交易日级（空仓日也调）。
- 🔴 **换月看 `is_main` 不看 `in_universe`**（后者 = 主力∪次主力 ⇒ 换月当天旧主力仍 True、原规则从不触发）；bars 缺该列 ⇒ 回退旧口径并在 `fut.unmodeled` 提示。对拍 `scripts\v2\质检\期货换月对拍.py`。

🔴 **三条会让人读错数的口径**（都实测踩过）：
1. **`size_fraction` = 保证金占权益比**（不是名义额占比！保证金率 ~9~15% ⇒ `0.95` ≈ **9.5 倍名义杠杆**，实测 1 万元撞 **10 次强平、−77%**）；1 万元下 `0.20`（=2000 元）又**一手都买不起**（单手保证金实测 C≈2400/SA≈2900/FG≈3600）⇒ 190 条决策全拒、0 成交。**1 万元下可行区间很窄。**
2. **`stats.decisions` 只数真决策**，`stats.holds` 是框架按 bar 落的显式无操作（两者之和 = 决策文件行数）。只看 `decisions` 会以为"决策凭空消失"。
3. **`equity` 是交易日级、按当日收盘计价**，行是 5 列 `(trading_day, 权益, 现金, 占用保证金, 浮盈)` —— 与 A 股/加密的列宽不同（产物层已按"取前两列"兼容）。**四道守卫（fail-closed，报错带出路）· 对拍脚本 · 因子层口径** → `references\期货回测守卫与口径.md`。

## 6. 排障（先看这几条）

| 症状 | 先查 |
|:--|:--|
| `保证金表抓取失败` 但跑了 | **正常回落**：用缓存（日志写缓存日期）—— 但报告里要说清"用的是哪天的费率" |
| `保证金表解析为空` | 页面结构变了：`_futsrc.parse_jifco_margin` 的段头/备注解析（⚠️ 历史踩过 `合约?` 写成"可选约" ⇒ 例外全静默丢失） |
| 某品种保证金异常低 | 备注里的**逐合约例外**没解析（近月合约更贵） |
| 库里某天少一批 bar | 账本 `note` 的 `drop:`（不可能值/结算价坏/非交易日）+ 日历是否覆盖该年 |
| 1 分钟只有几天 | **源硬限制**，不是故障；要长历史用 5m/60m/日线 |
| `trading_day` 看起来是"昨天" | 夜盘归属**正确**行为：`10-08 21:12` → `trading_day=10-09` |
| 主力映射可疑 / `prev_symbol` 怪 | `fut_oi_daily` 有无当日行；跑 `--heal-main` 修存量（幂等） |
