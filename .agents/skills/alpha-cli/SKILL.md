---
name: alpha-cli
description: 'A-data 因子(alpha)研究系统驱动手册(E:\A-data，md_tools alpha)。Use when 用户要加因子/写 alpha/问因子库有什么、某因子能不能用/算因子值/对拍因子/看 IC·IR·分层·严格门/看因子报告或指纹/金标对不上/扩库·批量加因子·转录/记因子研究结论或查台账，或提到 md_tools alpha、alpha note、alpha zoo、notes、rank IC、严格门、OPSET_VERSION、vwap=amount/vol。行情与日更走 data-cli；策略与回测走 strategy-dev/backtest-cli；本仓"因子"旧义指复权因子 adj_factor（biz.raw_adj_factor），不是本系统。'
---

# A-data 因子(alpha)研究系统驱动手册(alpha-cli)

> 代码正本 `scripts\md_tools\src\alpha.rs`(DSL/注册表/静态门/CLI) + `alpha_ops.rs`(算子核) +
> `alpha_panel.rs`(面板装配) + `alpha_bench.rs`(评估层) + `alpha_golden.rs`(金标对拍)。
> 定义数据 `scripts\md_tools\alpha\zoo\`（每 zoo 一个 `.jsonl`，另有 `notes\`）；口径正本 `.agents\docs\因子系统.md`（§15 中性化 / §18 六道闸 / §19 研究记录）。
> envelope 与退出码 `.agents\docs\CLI接口规范.md`。**本文件=铁律+路由**，长口径在 docs，别在技能里抄第二份。

## 0. 铁律(违反必错或必翻车)

1. **命名消歧**:本仓「因子」**旧义** = 复权因子 `adj_factor`(`biz.raw_adj_factor`)；本系统一律叫 **alpha**。用户说"因子"时先判是哪一层。
2. **`vwap = amount / vol`**(本仓 `vol` 单位=股、`amount` 单位=元 —— R1 全市场实测:与原始价中位相对偏离 0.54%)。⚠️ 不要照抄参考仓的 `amount*1000/(vol*100+1)`(tushare「手/千元」口径) —— 在本仓差 **10 倍**(实测 902.7%)。
3. **金标对拍不是 CLI 而是 Rust 测试**:`build.py test --release` 里的 `all_manifest_goldens_match_reference_implementation` —— manifest 驱动，**现 240 条**(硬底线 ≥23；金标来自 `HKUDS/Vibe-Trading`@`9a27a6e7`,MIT,`alpha\fixtures\goldens\NOTICE`) ⇒ **改了算子核必须跑 `build.py test --release`**,别只看 `alpha check`。
4. **`OPSET_VERSION`(现 `0.3.2-s5`)是因子指纹的一部分**:任何算子语义变更都要递增它(指纹 = `sha256(id ‖ 0x1f ‖ formula_text ‖ 0x1f ‖ OPSET_VERSION)`) ⇒ 历史 IC 报告自动失效。
5. **不加 Rust 依赖**(仓规):指纹用的 SHA-256 是自实现的;引依赖会触发 DuckDB C++ 冷编。
6. **fail-closed 四处**:`--market` 只收 `ashare`、`--freq` 只收 `day`(crypto 二期)、池水位落后事实层 **>5 天** ⇒ `rejected` rc=1、面板估算 **>4GB** ⇒ `rejected` rc=1(`alpha_panel::MEM_LIMIT_GB`,提示用 `--limit-days/--limit-codes` 采样)—— 一律不静默跳过、不静默 OOM。
7. **口径分叉优先登记,禁止调容差掩盖**:与参考仓的差异必须逐条写进 `alpha\LICENSE-NOTICE.md` 或对拍记录的"例外登记",并说明量级。
8. **源码/定义一律走 `edit`/`write` 工具**:shell 重定向回写会把 UTF-8 中文写成 `?`(不可逆,实测踩过)。`clippy`/`test` **不产出 release exe** —— 改完文案要 `build.py build --release` 才是你看的那份输出。

## 1. 命令路由

| 命令 | 用途 | 关键参数 | 退出码 |
|:--|:--|:--|:--|
| `alpha list [--zoo Z] [--family F] [--theme T] [--universe U] [--limit N] [--json]` | 因子清单（⚠️ **缺省 `--limit 50` 静默截断**：`--json` 报 `n_shown`/`n_total`；2026-10-30 实测 `n_total=240`） | 5 zoo:alpha101/gtja191/qlib158/academic/**adata(自研)**；`--family`=构造族(**不等于 IC 方向**)、`--theme` 口径会漂 ⇒ 选族优先 `--family` | 0 |
| `alpha show <id> [--brief] [--json]` | 单因子详情(公式/依赖列/暖机/来源/**已有 note 数**) | | 0/2 |
| `alpha check [--smoke] [--zoo Z] [--alpha ID] [--json]` | **静态门**(禁未来函数/列齐备/暖机/ID/唯一性);`--smoke` 在合成面板(300 日×20 码)上真跑三条硬门 | 不过 ⇒ rc=1 | 0/1/2 |
| `alpha panel --out F.csv\|.parquet [--pool P\|--codes F] [--universe-mode daily\|static] [--source ashare\|etf\|fut]` | 面板装配导出(对拍/排查) | `--start/--end/--min-listed-days/--limit-days/--limit-codes/--sample-seed`；`--allow-static-pit`/`--allow-partial-coverage` = **显式承担风险**才给 | 0/1/2/3 |
| `alpha compute --alpha ID --out F.csv\|.parquet [...]` | 单因子算值(long `ts_code,date,value`;**已按契约遮 universe**) | 同 panel | 0/1/2/3 |
| `alpha bench [--zoo Z\|--alphas a,b\|--theme T] [...] [--strict]` | 批量评估:rank IC/IR + 分层 + 随机对照 + 严格门 + BH-FDR + 指纹 + run 产物 | `--horizons/--horizon/--groups/--min-names/--oos-split\|--oos-folds/--strict-t/--fdr-alpha/--sort/--top/--out-dir`；组合视角 `--hold-n/--weight-mode equal\|score\|inv_vol\|risk_parity/--cost-bps/--capital/--neutralize/--benchmark`；期货独有 `--margin-budget/--margin-max-names` | 0/1/2/3 |
| `alpha compare <id1> <id2> [...] [--sort KEY]` | 多因子同判据对比(排序键 = **主期限**口径) | 同 bench | 0/1/2/3 |
| `alpha corr --run <run目录> [--json]` | **IC 序列相关矩阵**(A4):读 run 的 `ic_series/*.csv` ⇒ 逐因子 IC 相关(判同族冗余) | `--run` 必填 | 0/2/3 |
| `alpha runs list\|prune [--keep N] [--yes] [--dir D] [--json]` | **run 台账与保留**(产物只增不减):`list` 以磁盘为准并合并 `_台账.jsonl`(无台账会标出);`prune` 缺省 dry-run,`--yes` 才删 | `--keep N`；🔴 **`--keep 0` = `bad_args` rc=2**(拒绝,不静默清空)—— 引擎 `--help` 文案仍写"不删任何东西"，以实测/源码为准 | 0/2/3 |
| `alpha picks --alpha ID [--run R] [--side top\|bottom] [--n N] [--date D] [--diff] [--json]` | **照单执行清单**(P0-3):读 run 的 `holdings/<id>.csv`,默认最新一期;`--diff` 给与前一期的**同口径**新增/移出 | `--n`(默认 20)、`--diff` | 0/2/3 |
| `alpha note add\|list\|show\|check\|rm` | **因子研究记录**:把"什么数据范围 / 做了什么测试 / 得出什么结论"记在**因子自己身上**。三段必填 `--window/--test/--finding`;`--verdict usable\|watch\|rejected\|pending` 闭集;正本 = `<zoo>/notes/<id>.jsonl`(**只增不改**)+ 同目录 `.md` 人读视图;`rm --rid` 纠错(缺省 dry-run) | `--tag/--evidence/--metrics JSON/--run/--by`；口径 → docs §19 | 0/1/2 |

退出码:`0` 正常 / `1` 判据不过(负向夹具、静态门、池水位、内存守卫) / `2` 参数错 / `3` 运行错。

## 2. 评估口径(读数前必须知道)

- **远期收益** = `后复权开盘[T+1+H] / 后复权开盘[T+1] − 1`(总收益,含除权除息;入场价取 T+1 ⇒ 不看未来)。
- **有效样本** = 因子有限 ∧ 收益有限 ∧ `in_universe` ∧ **入场日可交易**(原始价非一字板/非停牌) ∧ 当日截面 ≥ `--min-names`(缺样本**丢弃**,不填 0)。
- **rank IC** = 逐日因子与收益各自求秩后的 Pearson;`mean/std(ddof=1)/t/IR/IC>0`。多重检验已实现 **BH-FDR**(`rows.csv` 的 `p_value/q_bh/reject_bh`;分类列仍是**校正前**口径)。
- **严格门**(`--strict`) = 与随机对照(截面内 shuffle,默认 5 seeds)**配对 t** + OOS(`--oos-split`;或 `--oos-folds K≥2` 多折,**任一所测折 ≤−thr 即 `reversed_strict`**)；阈值默认 2.0,**全量 >100 因子自动抬到 3.5**;分类 `confirmed_alive/train_only/reversed_strict/noise`。
- **A 股常见"严格反号"**:文献因子原方向失效是**已知现象**,不是 bug(2026-10-08 实测 10 个 `reversed_strict`)。
- 🔴 **horizon 与 h\*** 两条纪律:① 长 h 的 |t| 被**重叠窗**放大 ⇒ `h* = argmax|t|(h)` 只当**方向**判读,要按 h\* 下结论必须 `--horizon h*` 重跑,并以**非重叠组合视角**(`rows.csv` 的 `perf_ann_top/perf_sharpe_top/perf_mdd_top/perf_n_nonoverlap`)为准;② **主期限决定严格门** ⇒ 先扫多 horizon 看衰减形状,再定主期限重跑严格门(实测 ETF 池主期限 H=5 时动量族全判 noise,而 IC 随 horizon 单调升到 h120)。
- ⚠️ **IC 与组合视角必须同时看**:rank IC 是"全截面平均",会**系统性低估极端头部驱动**的因子(小截面尤甚)⇒ 结论要带 `perf/<id>.csv` 的 top/bottom 净值。
- ⚠️ **未建模项**逐条写在产物 `report.md` 与 `_provenance.json` 里(精确涨跌幅/ST/行业中性/流通市值 —— 市值中性化诊断已实现=`neut_resid_corr_max`;**成本已实现**=`--cost-bps`,不传=0)**下结论前先读这两块**。

## 3. 产物与复现

`报告/因子/<run_id>/` = `report.md`(人读) · `bench.json`(机器) · `rows.csv`(逐因子,6 位小数) ·
`panel_meta.json`(池/水位/采样/未建模/source) · `_provenance.json`(阈值/种子/指纹/n_trials) ·
`ic_series/*.csv`(top N 逐日 IC) · `group_equity/*.csv`(top N 分层净值) · `perf/*.csv` + `holdings/*.csv`(组合视角) · `margin/*.csv`(仅 `--source fut`)。
`run_id = alpha_bench_<zoo|sel>_<start>_<end>_<UTC时间戳>`（毫秒级；**同参数 + 同算子版本 ⇒ 逐位可复现**；同名目录已存在直接报错，不覆盖）。

## 4. 对拍与门禁

- 门禁「**因子域**」= `因子对拍.py --fast`（2026-10-30 实测 **14.3s**，rc=0，**4/4 判据**）：
  ① 静态门正向 **240/240** ok **且**负向夹具 **12/12** rc=1(负向不红 = 静态门是摆设)
  ② 面板装配 vs 策略层 `apps\strategy\sources.py`(键集双向 0 差 + 逐列值相等)
  ③ IC 口径 vs 独立 pandas 实现(逐日 IC ≤1e-11) ④ `--codes` 路径(rc=0、无误报池警告)。
- 门禁「**因子域交付档**」= `因子对拍.py --status --max-age-days 14`：查 `--full` 台账新鲜度 ⇒ **交付/发版前跑一次 `--full`**（2022~2026 × 300 只，实测 47.4s），否则交付档判红。
- 对拍记录在 `工作区\因子系统_20261008\对拍记录_S*.md`。

## 4.5 数据源分派 `--source ashare|etf|fut`（面板/bench/compute 共用）

| 值 | 取数 | 口径要点 |
|:--|:--|:--|
| `ashare`(缺省) | `biz.day_adj` + `biz.stock_universe` | 原路径，**逐位不变** |
| `etf` | ETF 事实层 `D:\A-data\fact\etf\etf_day`(价列 `*_adj`) | 同为后复权价列 + `raw_*` + `vwap=amount/vol` ⇒ 223→**240 条因子一行未改**;产物 `panel_meta.json` 有 `source` |
| `fut` | `ducklake_fut.fut_kline` 的**日线** | `adj_factor` 恒 **1.0**、日期列用 **`trading_day`**、横截面 = 主力连续码(`XX0.EXCH`)⇒ **换月跳空未建模**;`amount/vwap` 源侧无 ⇒ 该族因子 **NaN(不可用，不是无效)**;保证金量化只在本源生效(`--margin-budget/--margin-max-names`) |

- ⚠️ `--pool` 传**裸池名**(`etf_industry`),不是 `pool:etf_industry`;`--codes` 传**文件路径**(一行一码) —— 传逗号串会报"读不到"。
- 域语义正本：ETF → `.agents\docs\ETF域迁移与池子系统.md`(池族/成分) · 期货 → `.agents\docs\期货域.md` §9(全库扫描结论 + 坑) · A 股 → `.agents\docs\因子系统.md` §4 的 ETF 小节。
- 对拍口径：`alpha panel --source etf` vs `apps/strategy/sources.py::materialize_bars_etf`(逐列 ≤1e-15)。

## 5. 已知陷阱

1. **面板装配的 `list_date` 是 8 位整数**(`20240119`)不是 DATE —— 与 ISO 日期做字符串比较会让**2024 年后上市的新股整体被判"未上市"**(已修,改装配代码时要记得)。`list_date` 是**上市日**不是池成员起始日;上市满 N 交易日一律用**完整交易日历**算。
2. **`alpha compute` 的输出已遮 universe**(遮罩外恒 NaN);拿去和未遮罩的第三方实现对拍会得到假差异。
3. **退化窗口必须精确判恒值**(`is_constant`):`Σw/n` 未必还原原值(0.4 非二进制精确) ⇒ 两遍法方差会得到 `1e-34 > 0` 的假方差,把无定义的相关系数算成有限值。
4. **比较门对 NaN 严格传播**(返回 NaN),而参考仓 `.astype(float)` 把 NaN 比较当假值(→0.0):需要后者时用 `to_float` **显式**包裹,**不要**为单个因子放松全局语义。
5. **`--limit-days` 只裁"评估日"、不改滚动窗口**(R-01);`--limit-*` 是**固定 seed 采样**,不是"取前 N 个"(那会引入选择偏差)。
6. **同一表达式混用 `vwap` 与 `raw_*` 会被静态门拒**(两种价尺不能混算)。

## 6. 扩库（从参考仓批量加因子；**现役 240 条**：qlib158 95 / gtja191 85 / alpha101 36 / adata 17 / academic 7，2026-10-30 `alpha list --limit 2000 --json` 实测）

参考仓 = 本机 `D 盘` 下的 `Vibe trading\Vibe-Trading`（**目录名带空格**，引用时要加引号）。它的 zoo 是**全量**(alpha101 102/gtja191 192/qlib158 155/academic 13),且自带可用 venv ⇒ **用它的解释器跑它的实现**产金标(跨实现跨进程)。三步：

```
① 转录   %PY% scripts\v2\质检\因子扩库转录.py --zoo qlib158     # 参考 compute() 的 AST → DSL 候选
② 金标   %PY% scripts\v2\质检\因子扩库金标.py --zoo qlib158 --from-candidates <候选文件>
          # 确定性合成面板 + 参考 venv 产金标 + 维护 manifest(含按 zoo 清理)
③ 暖机   %PY% scripts\v2\质检\暖机声明同步.py                   # min_warmup_bars ← 引擎推导值
# 定义追加：字节级追加 zoo\<zoo>.jsonl（用 edit/write 工具，别用 shell 重定向）
# 验收：alpha check(0 invalid/0 warn) + build.py test --release(金标逐条) + 门禁「因子域」
```

⚠️ 转录真相源是**参考代码**不是 `formula_latex`(代码≠论文公式);**自动转录 ≠ 正确** —— 金标对拍才是裁判,过不了的要么修转录要么登记例外,不许硬塞进库。
跳过并登记的原因:递归平滑(`_sma/_wma`)、`ind_neutralize`(无行业)、`observed_over`、`.notna/.fillna`。
