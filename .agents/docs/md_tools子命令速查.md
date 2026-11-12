# md_tools 子命令速查（Rust 引擎 CLI 参考）

> **这是什么**：正式技术栈 = Rust，`scripts\md_tools\` 是它的 CLI。本文件是**每条子命令的用法与踩坑台账**，
> 2026-10-18 从必驻层 `AGENTS.md` 的「Rust 引擎速查」一节**逐字下沉** —— 理由：子命令清单会随功能增加而变化，
> 属于「按需读」，不该占必驻层预算（当时那一节 160 行、占必驻层 1/5）。
>
> **接口契约**（envelope `schema=1` / 退出码 `0/1/2/3` / 未知参数 fail-fast / 子命令级 `--help`）
> 正本 → `.agents/docs/CLI接口规范.md`。
> 🆕 **机器可枚举子命令（2026-10-20）**：`md_tools help --json` → envelope `data.commands=[{name,summary}]`
> （子命令清单的**单一来源** = `main.rs::SUBCOMMANDS`，usage 首行由它派生；Rust 单测钉住，
> 门禁「CLI 契约」域 F8 判「分派臂 ↔ 登记表」双向一致）。人读输出仍是 usage 全文，**逐字节不变**。
> **各域用法** → 技能：`data-cli`（数据层）/ `alpha-cli`（因子）/ `backup-cli`（备份）/
> `investment-desk`（知识库 `kb`）/ `crypto-cli`（加密）/ `pool-cli`（股票池）/ `log-cli`（日志）。
> **四环怎么跑**（**2026-10-20 起本节即正本**：原 `.agents\docs\Rust工作流与分层.md` 已并入本文并退役）：
> ① 编辑环 `build.py check`（自动注入 `--release`，实测 0.5~0.8 秒）· ② 验证环 `build.py test --release`
> （2026-10-19 实测全 target **484 例 / 16 个 target** —— **以命令输出为准，别抄数字**）·
> ③ lint 门 `build.py clippy --release`（~1.2 秒）+ 格式门 `build.py fmt -- --check`（常开）·
> ④ 交付环 `build.py build --release`（增量 6.6 秒 / no-op 0.6 秒）。
> **dev profile 全面禁用**（碰 dev = 10~30 分钟 + 7.4 GB，`build.py` 硬性拦截 --profile dev / cargo clean /
> CARGO_TARGET_DIR 改写）；`target/release` **永不清理**（实测 7.0 GB）；bash 里 cargo 不在 PATH ⇒ 一律走 `build.py`。
>
> ⚠️ **数字会过期**：「实测 421 例 / 清单 225 条」这类读数是**当时的实测值**，不是判据；
> 要当前值就跑命令本身（`build.py test --release` 的汇总行、`alpha list --json`）。
> **判据**：门禁「Rust 四环 test / lint 门 clippy / 格式门 fmt / 制品新鲜度 / 策略层测试」。


<!-- AGENTS-DOWNMIG-20261018 -->
## 1. Rust 引擎速查（2026-10-18 从 AGENTS.md 下沉，逐字保留）

### md_tools 全部子命令（build-biz / build-ind / alpha / crypto / backup / kb / lake-maintain …）+ 四环 + workspace + 冷编清单
> 原 `AGENTS.md` L536-L696（逐字；行尾与标题包裹为本轮所加；**行号指 2026-10-18 瘦身前的 836 行版本**）

### Rust 引擎速查（四环详情见本文开头「四环怎么跑」，2026-10-20 起为本仓正本）

- 判据：长期重复运行的计算/写入 → Rust（scripts/md_tools），单二进制制品模式，日更运维永不触发编译
- 子命令（2026-09-25 起全量 CLI 化，接口契约见 .agents/docs/CLI接口规范.md）：
  `build-biz`（复权入库；**2026-09-27 起过滤"不可能值"**：任一价 ≤0 或 vol<0 的 bar 不进业务层，
  与 NULL 占位同一 WHERE，fact_valid 对账口径同步——事故与修复见 工作区\无效价修复_20260927\；
  被过滤坏值按 码×日×问题 记入 `quality_events` 台账（**2026-10-01 起带处置闭环列
  `status`/`reviewed_at`/`review_note`** —— 实测 `open` 358 / `accepted` 11（2026-10-03），可区分「已复核」与「从未看过」），
  `import_log.dropped` 记无因子丢行
  —— ⚠️ **该列目前全库恒 0，不可当因子断供信号**（2026-10-01 全项目 review 实测：
  事实层 3,541,222,637 − 业务层 3,540,675,942 = 546,695 行的真实丢行里，无因子占 543,455
  却没有任何一日 `dropped > 0`；根因是它只在 2026-09-27 加列后**重导**的日才写入，
  而各日早已导入过。看因子断供请用 `biz.factor_gap`（`sum(gap_rows)`）或 T8 缺口归因）/
  `build-ind`（指标；**2026-09-29 起输出为 lake**：默认 `E:/A-data/ducklake_ind`，`--out` 传的是
  **lake 目录**，传 `.duckdb` 报 bad_args）/ `query-ind`（现算）/ `archive-month`（月归档）/
  `lake-maintain`（**日更收尾步**：`[--key biz|fin|idx|pools|ind|crypto|ann|rep|fut|bt|all] [--keep-snapshots N]
  [--dry-run] [--json]`，过期旧快照 + 清理无引用数据文件；实测 ind 快照 12→8、清理 3 文件、行数不变）【**2026-10-05 复测**：ind 已是 22→22、且「待删 8」长期不变（E/F 两侧一致）—— 该示例只是历史值，别当现状】【**2026-10-19 复测**：旧用法串只列 `biz|fin|idx|pools|ind|bt|all`，**实测 `--key crypto` / `ann` / `rep` / `fut` 均 rc=0**（`--key all` 遍历在役 9 + `bt` 输出 `[skip] bt 未迁移`）⇒ **四个新 lake 的键可用但未登记在用法串里**（同一句在 `md_tools` 源码用法文本，待同改）】/
  `status`（全链路新鲜度只读聚合，基准=事实层最新日，busy 不计失败；**2026-10-23 起人读模式的第一行固定打 `(人读表走 stderr；--json 走 stdout)`** —— 人读表整张走 stderr、stdout 只有 `--json` 的信封，见已知陷阱「只读 stdout 去消费人读视图」）/
  `alpha`（**因子(alpha)研究系统，2026-10-08 新增**，`scripts\md_tools\src\alpha*.rs`）：
  `list/show/check`（注册表 + 静态门，清单 **5 zoo 225 条**（2026-10-08 扩库：23→223；2026-10-10 新增本仓自研 zoo adata 2 条 = adata_etf_accel / adata_etf_trendq，来自 ETF 多因子实验），每条带**参考实现金标**，
  转录/金标/暖机同步三脚本在 `scripts\v2\质检\因子扩库转录.py`·`因子扩库金标.py`·`暖机声明同步.py`）；
  `--smoke` 在合成面板 20×300 上真跑三条硬门）/
  `panel`（面板装配导出，对拍用；**2026-10-10 起 `--source ashare|etf`** —— ETF 源读 `D:\A-data\fact\etf`（2026-10-17 起；旧名 `parquet_v2/etf`），A 股路径逐位不变）/ `compute`（单因子算值，long CSV，**输出已遮 universe**）/
  `bench`（rank IC/IR + 分层 + 随机对照 + 严格门 + 因子指纹 + run 产物 `报告\因子\<run_id>\`）/
  `compare`（多因子同判据对比，排序键 = 主期限）/ **`runs list|prune`**（**run 台账与保留，2026-10-08 批5 R-14**：
  `报告\因子\_台账.jsonl` 记每个 run 的 `run_id/created/n_factors/domain_fingerprint/out_dir`；
  `list` 以**磁盘目录为准**并合并台账（无台账的旧 run 显式标「无台账」），
  `prune --keep N` 缺省 **dry-run**、加 `--yes` 才删；**`keep=0` 显式拒绝（rc=2，不静默清空）**
  —— 2026-10-08 审查 B5C-2：本节原写"`keep=0` 一个都不删"，与 CLI 实际的 rc=2 拒跑不符
  （`picks`/`runs` 同一功能两个入口的文案与实现必须同口径）；
  ⚠️ 台账是索引不是真相 —— 删目录/换机器后台账仍在，`list` 也不会因台账坏行失效）/
  **`picks --alpha ID [--side top|bottom] [--n N] [--diff]`**（**照单执行，2026-10-08 P0-3**：
  读 run 的 `holdings/<id>.csv` 给最新一期清单，`--diff` 给与前一期的**同口径**新增/移出 ——
  `--n` 同时截两侧，避免"当前 5 只比前一期 12 只"的误导）/
 **`note add|list|show|check|rm`**（**因子研究记录，2026-10-12 用户要求**：把"在什么数据范围下
 做了什么测试、得出了什么结论"记在**因子自己身上**。三段必填 `--window`/`--test`/`--finding`，
 加 `--verdict usable|watch|rejected|pending`（枚举 fail-closed）、`--tag`/`--evidence`/`--metrics JSON`/`--run`。
 正本 = `<zoo>/notes/<alpha_id>.jsonl`（**只增不改**的追加台账，随注册表入库 —— 不放 `报告/`，
 那里已 gitignore）；人读视图 = 同目录 `.md`（每次 add 后整文件重生成，勿手改）；
 `list` 支持 `--alpha/--verdict/--tag/--limit` 过滤；`check` 做结构体检（解析/必填/因子存在/
 文件名一致/rid 唯一，rc=1）；`rm --rid` 是**纠错通道**（缺省 dry-run，`--yes` 才删，rid 不重编号）；
 `alpha show` 会带出记录数与最新结论。⚠️ 未知因子 id 拒绝落记录（fail-closed）；
 `load_registry` 只认 `*.jsonl` **文件** ⇒ `notes/` 子目录不污染注册表）/
 **首条实战记录**：`qlib158_std60` 5 条（240 因子盈亏比第一 → 策略盈亏比 1.682 → bench/4 折 OOS →
 风险与局限），另有 alpha101_040 / gtja191_005 / alpha101_016 / adata_etf_lowvol20 / academic_rmw /
 academic_cma 各 1 条（共 10 条 / 7 因子）；口径见 docs §19
 **2026-10-14 期货可用性修复批次**（缺陷单 F-1/F-2/F-4/F-5/F-7，口径与实测见 docs §20）：
 `bench/compare` 新增 `--theme`（与 `--alphas` 并集，与 `list --theme` 共用同一筛选函数）；
 `list` 新增 `--family` 与派生字段 **`family`（构造族）**——⚠️ 它是**构造族不是有效性方向**，
 实测 `theme=momentum` 97 条里 **48 条构造族是 reversal**；240 条既有 `theme` **已于 2026-10-15 重标**（48 条 momentum→reversal；读数以 `alpha list --theme momentum --json` 为准，勿抄本条数字）。
 `ic_count==0` 从 `dead` 里分出来单列 **`unavailable`**；`n_names/groups<2` 时 report **顶部**警告
 （`group_power_warning`）；`perf/<id>.csv` 追加 `ls_ret/ls_nav/top_nav_net/bottom_nav_net/ls_nav_net` + **`ls_nav_net_both`（14 列）** = 长腿净 − 空腿**义务**净（两腿成本都算；`cost=0` 时与 `ls_nav_net` 逐位相等）
 （**F-2 合成口径 = 两腿各自扣成本后做差**，不是两腿成本之和 —— 净口径未必更差，见 docs §20）；
 `bench --source fut` 新增 **`--margin-budget` / `--margin-max-names`**（非 fut 源给了 ⇒ rc=2 fail-closed）
 + 新产物 `margin/<id>.csv`。A 股/ETF 路径**逐位不变**已对拍（451 项 ×2 全过）。
  P0 组合视角读数（换手率/持仓重合/年化/夏普/回撤/对基准超额）随 `alpha bench` 落
  `rows.csv` 与 `perf\<id>.csv`；口径（非重叠为主、基准=idx.open、成本未建模）见 docs §6.1
  ⚠ **视图（2026-10-08 审查批2 定稿）**：不带前缀的价类列（`open/high/low/close/vwap`）一律**后复权**；
  `raw_*`（含 `raw_vwap`）= 原始价（`raw_x = x/adj_factor`）。
  `vwap = amount/vol × adj_factor`（本仓 vol=股/amount=元，R1 实测；参考仓的 tushare 公式差 10 倍、
  其内联写法 `amount/(vol*100+1)` 差 **100 倍**，勿抄）；**同一表达式混用 `vwap` 与 `raw_*` 会被静态门拒**。
  🔴 修复史（两条 critical）：① `vwap` 曾是原始价 ⇒ 7 条 alpha101 因子与后复权 close 同层混用、
  被 adj_factor 支配（秩相关 0.83~0.88）⇒ 已改为同视图派生；② 15 条 gtja191 内联参考仓单位式
  ⇒ 真面板上 VWAP 项恒为 1/100（`gtja191_013` 与 `sqrt(high*low)` 秩相关 0.9999）⇒ 已改写用 `vwap` 列，
  金标在 `panel_refunit.csv` 上重生成。OPSET 随之 `0.3.1-s4 → 0.3.2-s5`（13 条因子 formula_text 未改但值变，
  只能靠 OPSET 让历史报告失效）。
  金标对拍是 **Rust 测试**不是 CLI；
  门禁「因子域」域 = `scripts\v2\质检\因子对拍.py --fast`（「因子域交付档」域 = `--status` 查 `--full` 台账新鲜度，
  把「全区间对拍」从可选变成交付要求；台账 `报告\因子\_对拍\<mode>\最新结果.json`）；
  详见 `.agents\docs\因子系统.md` 与技能 `alpha-cli`）/
  `crypto`（**加密域只读面板**：`status` 水位/规模（**读 `ducklake_crypto_v2`**；键仍 `crypto`，2026-10-28 P4 切库 —— 注册表第 6 条，`lakedb.LAKES` / `main.rs::LAKES` 同序 `biz,fin,idx,pools,ind,crypto,…`；2026-11-11 起帮助串已去掉旧序号）/ `query --symbol S [--freq]` 导出 K 线
  / `overview` 市场总览；落地在 Python 侧 `加密日更.py`，本子命令不联网）
  🆕 `crypto funding-validity --funding <parquet|目录> [--rows <csv>] [--out <csv>] [--json]`（**2026-10-28，B3 同源判据的机器出口**）：
  逐行判「这一行喂给回测引擎会不会让整轮被拒」，判定 = **`sim_core::crypto::funding_row_valid`**（与引擎 `load_funding` **同一个函数**，不是副本）。
  reason 码冻结为 `rate_null` / `mark_price_null` / `mark_price_nonpositive`（**顺序：rate 先判**）；`--out` 出 `symbol,funding_time,funding_rate,mark_price,is_valid,reason`；
  `--rows` 给抽样清单（字符串形态须等于 `CAST(funding_time AS VARCHAR)`），missing 会点名。⚠️ **与引擎的差异在处置**：引擎整轮拒跑（fail-closed），本命令逐行标记（好让业务层筛掉再喂）。
  口径正本与实测 → `.agents\docs\加密域数据源与完整性.md` §36 + `工作区\加密业务层重建_20261028\dev-cutover_自证_B3资金费同源判定_20261028.md`。
  🔴 **2026-10-28 起 `crypto status` 的"水位"= 逐标的覆盖率分位，不再是全库 `max(ts)`**（P6，缺陷实测：首行报"滞后 12.3h ok"而 528 只里只有 8 只在 6h 内新鲜）：
  人读表列 = `行数 / 新鲜/总 / 中位落后(h) / p90(h) / 全库最新(非水位) / 状态`；判据 = **中位落后 > `--cadence-hours`（缺省 26h）⇒ stale**。
  🔴 **落后的起算点（2026-11-06 修）**：`ts` 是**开盘**标记 ⇒ **`1d` 从「覆盖结束」（ts+24h）起算**（先前按 ts 算，日线 `now−ts` 恒 24~32h ⇒ 结构上永远 stale，老板："crypto 从没有 ok 过"）；1m/1h 等日内档仍按 `ts`（**读数逐值不变**），4h/8h 仍按 `ts`（**已知残差**：最多少报一个桶长）。`md_tools status` 的 `crypto` 节同源（`status.rs::lag_cover_correction_hours`）。口径正本 → `.agents\docs\加密域数据源与完整性.md` §35.6。
  🆕 **时区可见性（同日加固，lead 拍板）**：**人读首行打印两个时钟** —— `水位基准 = **系统 UTC** <t>；duckdb 会话墙钟 <t>，相对 UTC <±h>`（会话非 UTC 时追加 ⚠️）。
  落后小时一律按**系统 UTC**（`crypto.rs::utc_now_str()`，纯 `std::time`）算，SQL 侧时刻走**参数**而不是 `now()` ⇒ 会话时区怎么变都不漂（实测踩过 Rust duckdb=UTC / 本机 Python duckdb=本地+8，差 8.1h）。
  JSON 另加 `session_wallclock` / `session_tz_offset_hours` / `session_is_utc`。
  JSON **只加不改**：`symbols_total`(全库标的) / `symbols_with_data` / `symbols_fresh`(距水位≤6h，C7 同口径) / `symbols_fresh_now`(距现在≤节奏) / `median_lag_hours` / `p90_lag_hours` / `watermark` / `status_basis="median_per_symbol_lag"`；`latest`+`lag_hours` **保留原义**（全库 max，只作参考）；逐标的查询失败 ⇒ `status=unknown`（**不许回落成 max(ts) 判 ok**）。`md_tools status` 的 `crypto` 节同批改（note 首句 = 逐标的水位，判据同源）。
  **2026-10-15 缺陷清算（D-MMR/D-LIQFEE/D-FUNDIDX；口径正本 `.agents\docs\加密域数据源与完整性.md` §11）**：
  加密回测新增 `--maint-tiers <JSON>` —— **逐符号**维持保证金档位（**累进式**：每档只对该档区间乘自己的率，与旧的跳变式/简化全局表都不同）+ 可带逐符号强平费率；
  来源 = OKX 公开 `position-tiers`（**Binance `leverageBracket` 需签名、公开读不到**：实测 401 `-2014`，`www.binance.com/bapi` 五个候选路径全 404）**＋ Bybit 公开 `risk-limit`（免签名、与 Binance 命名一致，补 OKX 没有的那一半）**；
  生成器**正本** `scripts\v2\落地\加密维持保证金档位.py`（旧的一次性脚本 `工作区\缺陷清算_20261015\_gen_mmr_tiers.py` 已退役）→ `报告\元数据\crypto\mmr_tiers.json`（**覆盖 9 → 460 个符号**，逐符号强平费取 Binance `/fapi/v1/exchangeInfo` 的 `liquidationFee`；未覆盖 50 个在 `_meta.uncovered` 点名），**管线自动传**（`pl["maint_tiers"]` 可覆盖 / 置 `""` 关闭）。判据 = 落地回归 **CRYPTO-05**（`--self-test` 37 例 + 变异 8/8 能红），口径正本 `.agents\docs\加密域数据源与完整性.md` §11.3。
  产物新增：`crypto.costs.maint_tiers{path,symbols_used,symbols_uncovered,mode}`（**部分覆盖必须点名**：未覆盖的仍走简化表且留在 `unmodeled` 里）· `costs.liq_fee_source`(`explicit`/`maint_tiers_max`/`default_zero`/`liquidation_disabled`) + `liq_fee_unmodeled{,_symbols_n}` · `funding_interval_mode`(`observed`/`assumed_8h`/`off`) + `funding_intervals_h`（逐符号中位间隔）+ `funding_interval_warning` —— **跨 run 比年化前先看这三个字段**。
  🔴 **判断"强平费建模了没有"看 `liq_fee_unmodeled_symbols_n`（0 = 逐符号全覆盖），不是看 `liq_fee_source`** —— 后者描述的是**全局兜底率**，逐符号命中时根本不走它（2026-10-16 生产侧据此读错过一次）。
  ⚠️ **真实费率路径本来就按 `funding_time` 实际时刻逐笔结**（4h/8h/1h 全对）；"固定费率路径按 8h 槽位"是**假定口径**，两者互斥（旧注释只描述了一条，别照它改另一条 —— 本轮据此改过一次，实测后回滚）；
  ⚠️ **符号级强平费精确计费已做**（逐符号 `liq_fee_by_symbol`，来源 = Binance `exchangeInfo.liquidationFee`，2026-10-16 task-15 起全覆盖；旧文案"现为全局单一费率取最大"已过期）。
  **2026-10-23 杠杆/强平口径加固（P0/P1；口径正本 `.agents\docs\加密域数据源与完整性.md` §28）**：
  新增 opt-in 旗标 `--notional-lev`（目标名义 = 权益×weight×倍数，缺省 1.0）· `--leverage-brackets <JSON>`（逐标的杠杆档位，超限**拒单点名**、未覆盖**点名写"未检测"**）· `--symbol-filters <JSON>`（step/tick 取整 + **minNotional 不足拒单**）· `--liq-fee-fallback <off|exchange_worst|数值>` · `--liq-partial [--liq-partial-buffer]` · **`--liq-trigger <extreme|liqprice|close>`**（缺省 extreme = 现行为；`liqprice` = 成交价改用与判据自洽的**爆仓价** = **最接近交易所**；`close` 偏乐观，只当乐观下界 —— 实测 `extreme` 的成交价比爆仓价多亏 **29%~55%**，见 `加密域数据源与完整性.md` §28.9）；
  生成器 `scripts\v2\落地\加密杠杆与下单规则.py` → `报告\元数据\crypto\leverage_brackets.json` + `symbol_filters.json`（各 522 符号；`--self-test` 10 例 / `--verify`）；
  产物新增 `crypto.costs.liquidation_fee{…,effective_rate_by_symbol,uncovered_symbols,modeled}` · `crypto.leverage_caps{…}` · `crypto.order_filters{…}` · `crypto.liquidation_partial{partial_n,full_n,not_curable_n}` · `crypto.notional_leverage{…}` · **`crypto.liquidation_trigger{…}`** · `liquidations_partial_n/_full_n`；
  `--leverage/--liq-fee-rate/--maint-tiers/--exit-fill/--taker-rate/--maker-rate/--slippage` 同时补上 **`strategy backtest` CLI 入口**（异域传了即 rc=2）。
  **2026-10-24 DEF-20261024-02**：新增 `--liq-order <fill_first|legacy_liq_first>`（别名 `--liq-vs-fill-order`；`pl`/`CONFIG` 键 `liq_order`）——
  同一根 bar 内「强平」与「当根开盘撮合」的先后。**缺省 `fill_first` = 唯一正确语义**（老板 2026-10-24 二次裁决
  「错误的就把它消除掉」）：先把当根开盘的平/减仓单按开盘价成交，再对剩余仓位判强平。
  旧次序降级为 `legacy_liq_first`（**仅供复现 2026-10-24 之前的 run**；三处打标：stderr `WARN:`+`[warn]` ·
  产物 `crypto.liq_order.deprecated=true` · 文档禁令；旧拼法 `liq_first` 仍可解析但统一升级成 legacy 名）。
  配套新增观测项 `--violent-bar-threshold`（缺省 0.15，**只影响观测不影响成交**）与产物
  **`crypto.fill_slippage_exposure{threshold,n_close_fills,violent_bar_fills_n,violent_bar_fills_share,note}`**
  （A 股/期货给顶层 `applicable=false` + 0/null —— 三域同一把尺子）；口径正本 §30 / 技能 `backtest-cli` §2.2c。
  🔴 **部分强平在单标的逐仓下多数"救不活"**（单位亏损 > 单位维持保证金释放 ⇒ `NoCure` ⇒ 整笔了结；只有**跨档位**仓位可自愈）—— `not_curable_n` 是显式登记，不是"没生效"。
  **D7 溢写**（同行清算）：策略执行连接（`apps\strategy\ctx.py`）现显式设 `threads=4 / memory_limit=4GB / temp_directory`（与 `sources.py` 六处同口径；解析优先级 **显式参数 > `ADATA_STRATEGY_TMP` > `_state\tmp\strategy`**，目录建不出即 `BadArgs` fail-closed）
  —— 修前一次回测在 `apps\.tmp` 堆 **47.5GB**；判据 = `apps\.tmp` 新增文件数 = 0（回归 `cd apps && %PY% strategy\tests\run_all.py --only spill`）。
  **D8 存档解析**（同行清算）：`95-网页存档` 的 `.md` 缺 frontmatter ⇒ 解析失败（kb 只打一行 stderr 就丢）。已补 3 个存量文件、**解析失败 0**；
  判据 = `kb stats` 新增 `n_archive_missing_frontmatter`（非 0 ⇒ 抓取脚本绕过了正式入口 `知识库源存档.py::ensure_md_frontmatter`），回归 `落地回归 KB-SRC-01`。/
  `backup`（整仓快照：`snapshot|list|prune|verify` + **`restore`**（**2026-09-30 新增**：回拷快照到目标，覆盖在役仓库须 `--yes`、异路径配 `--rewrite-catalog`、`--verify` 逐文件核对）/ **`anchor`**（数据层锚点）/ **`auto`**（锚点变了才打；**2026-10-23 起 = 抢锁在算锚点之前 + 判活 + 背压**：锁被**活着的**写者持有 ⇒ `skip/reason=locked`（**不抢锁**，写者已退出才宽限 120 s 回收）；`dest` 下已有写者还活着的 `_COMPLETE=False` ⇒ `skip/reason=in_progress`；写者已退出 ⇒ `incomplete_recent` 宽限 6 h；`--dry-run` 用 `blocked_by` 预答「真跑会不会被拦」。口径与实测 → 技能 `backup-cli` §0.7 / `references\锚点与自动备份.md`）/ **`hook`**（注册为 Windows 计划任务，`install|status|uninstall`），硬链接去重 + 时间桶保留 + 空间守卫）/
  `mirror`（**已退役**：只读镜像 `indicators.duckdb` → `E:\A-data\mirror\`；lake 化后指标消费直连
  `ducklake_ind\`（MVCC），子命令本体暂留但不再是日更步骤，`mirror\` 也自 2026-09-29 起排除出所有备份档）——
  `kb`（**投资知识库 + 投研台，2026-10-06 新增**，`scripts\md_tools\src\kb.rs`）：
  `stats [--vault DIR]`（库体检：**三分计数** 纳入检索 / 显式排除 `kb_index:false` / **解析失败**（含原文 warnings）
  + decide 签字统计 + 台账进度）/
  `search TEXT [--level L] [--tag T] [--limit N]`（**自建中文 bigram + BM25**，k1=1.2/b=0.75，`--limit` 缺省 8；
  🔴 **本机是有 fts 扩展的**（2026-10-06 当场实测：`INSTALL fts` + `LOAD fts` 成功，duckdb 1.5.5）——
  不用它的**真原因**是**中文不可用**：默认参数查「市场情绪」返回**空**；调参后能召回但 `regex` 模式把整段 CJK
  当**一个 token**（查「市场情绪」命中「市场情绪指标梳理」却漏「…周报：市场情绪仍偏强」）；上游
  `opensearch_standard` 分词器只在更新的扩展构建里 ⇒ 自建 bigram 索引，不依赖全文索引扩展）/
  `find PATTERN [--glob] [--context N] [--path-only] [--case] [--json]`（**grep 优先通道**：逐行字面匹配，给
  **绝对路径 + 绝对行号 + 行窗**，可直接喂 `read` 的 offset；空格分词 = **AND**；缺省只搜正文，
  `--path-only` 改为只认路径（标题/日期/机构）。🔴 **检索路由：先 `find` 定位、再 `search` 补语义** ——
  外部预注册研究实测：用摘要索引路由，金标文档定位率仅 **52.0%**，而 grep 是 **80.4%**（端到端 47.1% vs 72.5%），
  机理是 **44% 的问题与自己的摘要没有任何共同词** ⇒ 拿摘要当路由会把人指到错文件）/
  `advise --code C --dir long|short|watch [--stop P] [--price P] [--hold-days N] [--reason R] [--asof YYYYMMDD] [--with-baserate]`
（**下单前建议**：市场状态数字 + 底线集裁决 + 检索证据 + 反向论证；rc=1 表示触及底线拒），
  `advise --batch FILE.json`（**批量裁决**，契约 A：读策略产的 `signals.json` 逐条跑同一条管线，
  **任一信号被拒则 rc=1**；每条的完整建议仍**逐条落台账**，批量只额外给一张总表；
  `schema` 必须显式为 1、`signals` 不能为空 —— **空文件不当作「全部通过」**）。
  🔴 **`watch` 不适用 BASE-01**（无止损不许**下单**）—— watch 的定义就是「不打算下单」，
  2026-10-06 批量模式端到端实测发现旧实现把 watch 也踩成「触及底线集」并 rc=1；
  修后 detail 明写「不适用」而非「合格」，且 long/short 缺止损**照样拒**（不开后门）。

  `log [--days N]`（台账状态）、`review [--days N] [--month YYYY-MM] [--write]`（台账复查：按**卡内基准日 + 交易日历**算
  D+1/D+5/D+20 真实前瞻收益 + **归因 2×2**（方向命中 × 做没做）；`--month` 按**建议日**取整月、与 `--days` 互斥；
  `--write` 落 `90-日志/月报/YYYY-MM.md`（带 `kb_index: false` ⇒ 显式排除，**不覆盖**））、
  `self-check`（**诚实性自检**，2026-10-06 新增）：在**真库真数据**上逐条验证「这工具会不会骗我」——
  丢卡 / 无来源 / 检索不硬凑 / 过期标注 / 取代链 / 前视闸门 / 方向判断 / 无止损不放行 / 基率默认关。
  🔴 **缺样本判 SKIP，绝不假绿**（库里没登记过取代关系就不能说「取代链已验证」）；**任一项 FAIL ⇒ rc=1**；
  判据能红已实测：临时 vault 放一张 `source.ref` 为空的卡 ⇒ S2 判红并指名报出该卡。
  ⚠️ 自检第一版**判红了自己**：S3 用了「自检用的不可能命中的词」当「必然不命中」的查询，
  而其中含真 bigram（自检/用的/命中…）⇒ 返回 8 条是**正确的**；S6 期望 `20191015` 而 `card_known_at` 返回带连字符的 ISO。两条都是检查项的前提错，不是工具缺陷。
  `decide --date D --code C [--seq N] (--did|--not) [--why T]`（**回填「做没做」**——归因闭环的输入：
  没有它就分不清「规则错」与「执行错」；只对**已存在**的建议台账回填，且**默认不覆盖**）。
  —— vault 在 `E:\投资知识库\`（**独立 git 仓**，DEC-6），可用 `ADATA_KB_VAULT` 或 `--vault` 覆盖；
  🕐 **保质期已被消费**（2026-10-06）：`review_by` 早于参照日即标 `⏳ ⚠ 已过保质期 N 天`，`--json` 给
  `shelf_life_days`（有符号）与 `expired`；参照日 = `kb search` 用今天、`kb advise` 用**基准日**
  （同一张 2018-11-27 的研报卡：今天看「已过期 2772 天」，`--asof 20190115` 看「还剩 43 天」）；
  🔴 **知识前视闸门**：`--asof` 回看时知识库**也**按知识日期（研报卡 id 前缀 `RP-YYYYMMDD`）截断到基准日，
  被滤条数**显式上报**；`METHOD/PRAC/DISC` 这类方法论与纪律卡无时点、任何基准日都可用。
  ⚠️ **检索面去噪**（2026-10-06）：卡模板行（行级 DF ≥30% 的重复行）**不入 snippet**；结果做
  **标题系列多样性**（同系列在前段最多 2 条、不足则回填）—— 实测查「市场情绪」原本 top5 全是同系列周报。
  🔴 **基率默认关闭**（`--with-baserate` 才启用，且输出标注**不得据此下单**）—— 2026-10-06 本人拍定；
  原口径用「下一个同类事件」当持有期末、两事件最大间隔 **2003 天**，报出的极值实为跨年总涨跌 ——
  **该口径已修**（固定持有期 = 事件后第 N 个**交易日** + 全市场基准对照 + 分位数 + 前后半段稳定性 +
  幸存者偏差声明）；修完**仍默认关**，因为它是「历史同形态的分布」而不是对未来的判断。
  `--asof` **必须恰好是该标的的一根 bar**，否则 `rejected` rc=1，**绝不静默退到最近一天**（防前视）；
  ⚠️ **收益率一律用后复权价**（`day_adj`）；真实价 = `close / raw_adj_factor.adj_factor`，
  且两表 `trade_date` **一个是 DATE 一个是 VARCHAR 'YYYYMMDD'**（2026-10-06 实测炸过）。
  🔗 **取代链（G，2026-10-06）**：卡片可写 `supersedes` / `superseded_by` / `valid_from` / `valid_to`；
  **`superseded_by` 非空的卡不进检索面**（但仍计入库、不删卡）—— `kb stats` 报「已被取代 N 张」，
  `kb search` 报被滤条数（**检索没命中 ≠ 库里没有**，也可能是已被取代）。两条失效通道互相独立：
  `valid_to` = 人工登记的失效线（参照日 = 基准日）、`superseded_by` = 被新卡取代。
  🔴 **2026-11-12（DEF-20261111-22）：`null` / `~` / `None` 一律视为「无值」**（大小写不敏感、去引号后判）
  —— 不算取代指针、不判「已被取代」、不参与签字判定；此前 `superseded_by: null` 会把卡静默踢出检索面。
  **门禁 K8 断言「悬挂引用 = 0」（FAIL 级）** —— 指针写错一个字符的后果不是报错而是**静默回到旧结论**；
  不对称（只登记一个方向）判 WARN、自指判 FAIL。**知识库域判据现为 K1~K12**（2026-10-06 加 K9 检索冒烟、
  K10 惰性知识计数）：K9 = 拿真卡正文串去 find/search 查它自己（K5 验「计数一致」、K9 验「检索真的能用」
  —— 计数对而检索死是可能的）；K10 = 从未被任何建议引用过的卡数，**WARN 不 FAIL**（有闲置卡不是缺陷，
  它衡量「这库有没有被用起来」，但必须报出来）。两条**都能故意改坏而判红**已实测。⚠️ **只认人工登记的指针，不做相似度自动取代**
  （外部证据：余弦区分「矛盾/同义改写」AUROC 仅 0.59 ≈ 随机）；⚠️ **字段值里不许写行内注释**
  （解析器把 `:` 之后的一切都当值，会造出悬挂引用）。
  设计正本：`工作区\投资知识库_20261006\设计方案_20261006.md`（DEC-1~DEC-13）；技能：`.agents\skills\investment-desk\`）/
  全部支持 `--json`（envelope schema=1 走 stdout）+ 退出码 0/1/2/3（bad_args→2 / rejected·db_locked→1）；
  未知参数 fail fast（不再静默忽略）；**子命令级 `--help` 可用（2026-09-30 CLI 审计后补齐，退出 0）**
- 四环（全部经 build.py 包装，实测基线）：编辑环 check（0.5~0.8 秒）→ 验证环 test --release（**2026-10-08 复测：workspace 全 target 共 348 例**（md_tools **186** / sim_core 52 / strategy 85 / 其余 25），其中 kb.rs **59 例** / 0 失败；⚠️ 2026-10-08 审查 L11-04 更正：本行原写 258 例 / md_tools 96（漂移 90 例）；**2026-10-11 复测：共 354 例**；**2026-10-13 复测：共 421 例**（md_tools **211** / sim_core **69**（含期货口径 17：`fut.rs` 9 + `pf_fut.rs` 8）/ strategy **92**（含期货引擎 7：`engine_fut.rs`）/ 其余 49））→
  lint 门 clippy --release + 格式门 fmt -- --check → 交付环 build --release（增量 6.6 秒 / no-op 0.6 秒）
- **dev profile 全面禁用**：碰 dev = DuckDB C++ 冷编 10~30 分钟 + 7.4 GB —— build.py 硬性拦截
  （强制注入 --release、拒绝 --profile dev、拒绝 cargo clean、锁死 CARGO_TARGET_DIR）
- Cargo workspace：库根 Cargo.toml（成员 scripts/md_tools + apps/sim_train_rs + crates/sim_core +
  apps/strategy_rs **四个已落地成员**），Cargo.lock 权威在库根；
  `sim_core` = **策略层口径层**（2026-09-24 抽自 sim_train_rs：rules 停牌·涨跌停 / portfolio 组合会计·费用·T+1 批次账本 / perf 回撤 / fmt 舍入·千分位），
  供 sim_train_rs 与 strategy_rs 共用，**防口径分裂**（设计见 工作区/策略层设计_20260923/策略层设计方案_20260923.md）；
  `apps/strategy_rs` = 策略层 Rust 侧（撮合引擎 binary `strategy` + 股票池 CLI `strategy pool`，2026-09-24 落地；
  策略文件在 `apps\strategy\examples\{ashare,crypto}\`（**分域**：A 股 / 加密，loader 强制校验目录与 universe 一致），回测产物区 `报告\回测\` 见 .agents/docs/回测产物规范.md）
- sim_train_rs 已接管 `serve` / `watch` / `tui`（**`/mtw` 控制台 2026-09-23 起走 Rust 二进制**；契约互验 = 25 项测试 + 27 例 HTTP golden）
- 冷编触发清单（动前先告知用户）：新增/升级依赖、改 features、升级 rustc、删 target/release —— 均 30 分钟级
