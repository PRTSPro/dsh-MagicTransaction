---
name: alpha-cli
description: 'A-data 因子(alpha)研究系统驱动手册(E:\A-data，md_tools alpha + alpha_ops/alpha_panel/alpha_bench)。本技能应在用户要求"加个因子/写个 alpha/因子库有什么/因子能不能用/这个因子有效吗"、"算因子值/对拍因子/因子 IC/IR/分层/严格门"、"跑因子 bench/因子报告在哪/因子指纹"、"因子金标/对拍不合格/因子引擎报错"、"扩库/批量加因子/转录参考因子"、"这个因子研究过吗/记录一下这条因子的结论/因子研究台账"，或提到 md_tools alpha、alpha note、alpha/zoo、notes/、alpha.jsonl、rank IC、严格门、OPSET_VERSION、vwap=amount/vol 时使用。行情数据与日更走 data-cli；策略文件与回测走 strategy-dev/backtest-cli；"因子"在本仓旧义指复权因子 adj_factor（那是 biz.raw_adj_factor，不是本系统）。'
whenToUse: '当用户说「加因子/写 alpha/因子清单/算因子/因子对拍/IC IR/分层/严格门/因子 bench/因子报告/因子指纹/扩库/批量加因子」等，或 Agent 需要驱动 md_tools alpha、改 scripts\md_tools\alpha\zoo\*.jsonl、跑扩库三脚本、判"某因子能不能用"时。'
---

# A-data 因子(alpha)研究系统驱动手册(alpha-cli)

> 代码正本 `scripts\md_tools\src\alpha.rs`(DSL/注册表/静态门/CLI) + `alpha_ops.rs`(算子核) +
> `alpha_panel.rs`(面板装配) + `alpha_bench.rs`(评估层) + `alpha_golden.rs`(跨仓金标对拍)。
> 定义数据 `scripts\md_tools\alpha\zoo\*.jsonl`；详细口径 `.agents\docs\因子系统.md`。
> envelope 与退出码契约 `.agents\docs\CLI接口规范.md`(与数据层同契约)。

## 0. 铁律(违反必错或必翻车)

1. **命名消歧**:本仓「因子」**旧义** = 复权因子 `adj_factor`(`biz.raw_adj_factor`);
   本系统一律叫 **alpha**。用户说"因子"时先判是哪一层,别把两件事混在一起。
2. **`vwap = amount / vol`**(本仓 `vol` 单位=股、`amount` 单位=元 —— R1 全市场实测:
   与原始价中位相对偏离 0.54%)。⚠️ **不要照抄参考仓的 `amount*1000/(vol*100+1)`** ——
   那是 tushare「手/千元」口径,在本仓差 **10 倍**(实测 902.7%)。
3. **金标对拍不是 CLI 而是 Rust 测试**:`cargo test` 里的 `all_23_goldens_match_reference_implementation`
   (金标来自 `HKUDS/Vibe-Trading`@`9a27a6e7`,MIT,见 `alpha\fixtures\goldens\NOTICE`)。
   ⇒ **改了算子核必须跑 `build.py test --release`**,别只看 `alpha check`。
4. **`OPSET_VERSION` 是因子指纹的一部分**:任何算子语义变更都要递增它
   (指纹 = `sha256(id ‖ 0x1f ‖ formula_text ‖ 0x1f ‖ OPSET_VERSION)`) ⇒ 历史 IC 报告自动失效。
5. **不加 Rust 依赖**(仓规):指纹用的 SHA-256 是自实现的;引依赖会触发 DuckDB C++ 冷编。
6. **fail-closed**:`--market` 只收 `ashare`、`--freq` 只收 `day`(crypto 二期),
   未实现值一律 `bad_args` rc=2,**不静默跳过**。池水位落后事实层 >5 天 ⇒ `rejected` rc=1。
7. **口径分叉优先登记,禁止调容差掩盖**:与参考仓的差异必须逐条写进
   `alpha\LICENSE-NOTICE.md` 或对拍记录的"例外登记",并说明量级。

## 1. 命令路由

| 命令 | 用途 | 关键参数 | 退出码 |
|:--|:--|:--|:--|
| `alpha list [--zoo Z] [--theme T] [--universe U] [--limit N] [--json]` | 因子清单（⚠️ **缺省 `--limit 50` 会静默截断**：`--json` 的 `n_shown`/`n_total` 自报，问规模给大 `--limit`；2026-10-19 实测 `n_total=240`） | 5 个 zoo:alpha101/gtja191/qlib158/academic/**adata(本仓自研)** | 0 |
| `alpha show <id> [--brief] [--json]` | 单因子详情(公式/依赖列/暖机/来源) | | 0/2 |
| `alpha check [--smoke] [--zoo Z] [--alpha ID] [--json]` | **静态门**(禁未来函数/列齐备/暖机/ID/唯一性);`--smoke` 真跑合成面板(20×300)三条硬门 | 不过 ⇒ rc=1 | 0/1/2 |
| `alpha panel --out F.csv\|.parquet [--pool P\|--codes F] [--universe-mode daily\|static] [--source ashare\|etf]` | 面板装配导出(对拍/排查) | `--start/--end/--min-listed-days/--limit-days/--limit-codes/--sample-seed` | 0/1/2/3 |
| `alpha compute --alpha ID --out F.csv\|.parquet [...]` | 单因子算值(long `ts_code,date,value`;**已按契约遮 universe**) | 同上 | 0/1/2/3 |
| `alpha bench [--zoo Z\|--alphas a,b] [...] [--strict] [--oos-split D] [--horizons 1,5,20] [--horizon 5] [--groups 5]` | 批量评估:rank IC/IR + 分层 + 随机对照 + 严格门 + 指纹 + run 产物 | `--sort ir\|ic_mean\|t`、`--top N`、`--out-dir D`(默认 `报告/因子`) | 0/1/2/3 |
| `alpha compare <id1> <id2> [...] [--sort KEY]` | 多因子同判据对比(排序键 = **主期限**口径) | 同 bench | 0/1/2/3 |
| `alpha corr --run <run目录> [--json]` | **IC 序列相关矩阵**(A4/2026-10-10):读 run 的 `ic_series/*.csv` ⇒ 逐因子 IC 相关矩阵(判同族冗余) | `--run` 必填 | 0/2/3 |
| `alpha runs list\|prune [--keep N] [--yes] [--dir D] [--json]` | **run 台账与保留**(产物只增不减):`list` 以磁盘目录为准并合并 `_台账.jsonl`(旧 run 标「无台账」);`prune` 缺省 **dry-run**,`--yes` 才删,`--keep 0` = **bad_args rc=2（拒绝；须 N≥1）** | `--keep N` | 0/2/3 |
| `alpha picks --alpha ID [--run R] [--side top\|bottom] [--n N] [--date D] [--diff] [--json]` | **照单执行清单**(P0-3):读 run 的 `holdings/<id>.csv`,默认最新一期;`--diff` 给与前一期的**同口径**新增/移出(`--n` 同时截两侧) | `--n`(默认 20)、`--diff` | 0/2/3 |
| `alpha note add\|list\|show\|check\|rm` | **因子研究记录(2026-10-12)**:把"什么数据范围 / 做了什么测试 / 得出什么结论"记在**因子自己身上**。三段必填 `--window/--test/--finding`;`--verdict usable\|watch\|rejected\|pending` 闭集;正本 = `<zoo>/notes/<id>.jsonl`(**只增不改**,随注册表入库)+ 同目录 `.md` 人读视图;`show` 里 `alpha show` 也带出来;`rm --rid` 纠错(缺省 dry-run)。口径 docs §19 | `--tag/--evidence/--metrics JSON/--run/--by` | 0/1/2 |

退出码:`0` 正常 / `1` 判据不过(负向夹具、静态门、池水位) / `2` 参数错 / `3` 运行错。

## 2. 评估口径(读数前必须知道)

- **远期收益** = `后复权开盘[T+1+H] / 后复权开盘[T+1] - 1`(总收益,含除权除息;入场价取 T+1 ⇒ 不看未来)。
- **有效样本** = 因子有限 ∧ 收益有限 ∧ `in_universe` ∧ **入场日可交易**(原始价非一字板/非停牌) ∧ 当日截面 ≥ `--min-names`(缺样本**丢弃**,不填 0)。
- **rank IC** = 逐日因子与收益各自求秩后的 Pearson;`mean/std(ddof=1)/t/IR/IC>0`。
- **严格门**(`--strict`) = 与随机对照(截面内 shuffle,默认 5 seeds)**配对 t** + OOS 70/30;
  阈值默认 2.0,**全量 >100 因子自动抬到 3.5**;分类 `confirmed_alive/train_only/reversed_strict/noise`。
- **A 股常见"严格反号"**:2026-10-08 实测（当时 zoo 23 条 / 300 只 / 2022~2026）10 个 `reversed_strict` —— 文献因子原方向失效是**已知现象**,不是 bug。
- 🔴 **horizon 与 h\* 的两条纪律（2026-10-11 实测）**：
  ① **长 h 的 |t| 会被重叠窗放大** —— 远期收益是 [T+1, T+1+H] 重叠取样 ⇒ h120 的 t 与 h5 的 t **不可直接比**，
   `h* = argmax|t|(h)` 只当**方向**判读；要按 h\* 下结论必须 **`--horizon h*` 重跑**，并以
   **非重叠组合视角**（`rows.csv` 的 `perf_ann_top`/`perf_sharpe_top`/`perf_mdd_top`/`perf_n_nonoverlap`）为准。
  ② **主期限决定严格门**：严格门在**主期限**上算 ⇒ 主期限取错会把真因子判成 noise ——
   实测（池 `etf_asset`，111 只 × 2603 日）：主期限 H=5 时动量族全判 `noise`，而它们的 IC 随 horizon
   **单调升到 h120（0.04→0.11）**且组合视角为正 ⇒ **先扫多 horizon 看衰减形状，再定主期限重跑严格门**。
- ⚠️ **小池（20~30 只）筛因子**：统计功效够（n≈25 ⇒ 日 IC 的 SE≈0.004，IC 0.02 即 t≈4），
  但**组合视角比 IC 更关键**（"IC 高 ≠ 组合好"本仓已第 8 次撞到）；池越小，尾部剔除/权重口径的影响越大。
- ⚠️ **多重检验=BH-FDR 已实现并报告**(`rows.csv` 的 `p_value/q_bh/reject_bh`;分类列仍是**校正前**口径;deflated Sharpe 未做)、**未建模**:精确涨跌幅/ST/**行业中性（市值中性化诊断已实现=`neut_resid_corr_max` 列,见因子系统.md §15）/**T+0 日内卖出**(T+1 卖出约束在评估口径下**自动满足**:T+1 入场、T+1+H 出场,H>=1 ⇒ 最早 T+2 卖出)/流通市值;**成本已实现**:`--cost-bps`(A2 成本模型,换手与 side_stats 同源)——不传=0(不扣)
  —— 产物 `report.md` 与 `_provenance.json` 里逐条写着,**下结论前先读这两块**。

## 3. 产物与复现

`报告/因子/<run_id>/` = `report.md`(人读) · `bench.json`(机器) · `rows.csv`(逐因子,6 位小数) ·
`panel_meta.json`(池/水位/采样/未建模) · `_provenance.json`(阈值/种子/指纹/n_trials) ·
`ic_series/*.csv`(top N 逐日 IC) · `group_equity/*.csv`(top N 分层净值)。
`run_id = alpha_bench_<zoo|sel>_<start>_<end>_<UTC时间戳>`。**同参数 + 同算子版本 ⇒ 逐位可复现**。

## 4. 对拍与门禁

- 门禁「因子域」域 = `python scripts\v2\质检\因子对拍.py --fast`(实测 9s,rc=0):
  ① 静态门正向 23/23 **且**负向夹具 10/10 rc=1(负向不红 = 静态门是摆设)
  ② 面板装配 vs 策略层 `apps\strategy\sources.py`(键集双向 0 差 + 逐列值相等)
  ③ IC 口径 vs 独立 pandas 实现(逐日 IC ≤1e-9)。
- 交付/发版用 `--full`(2022~2026 × 300 只)。对拍记录在 `工作区\因子系统_20261008\对拍记录_S*.md`。

## 4.5 ETF 数据源（2026-10-10）

- `--source ashare`（缺省）与 `--source etf`（`D:\A-data\fact\etf\etf_day`，价列 `*_adj`）—— 五个取数点全按源分派，A 股路径逐位不变；
- ⚠️ `--pool` 传**裸池名**（`etf_industry`），不是 `pool:etf_industry`；
- 口径零改动（ETF 同为后复权价列 + raw_* + vwap=amount/vol）；产物 `panel_meta.json` 有 `source`；
- 对拍口径：`alpha panel --source etf` vs `apps/strategy/sources.py::materialize_bars_etf`（逐列 ≤1e-9）。

## 5. 已知陷阱

1. **面板装配的 `list_date` 是 8 位整数**(`20240119`)不是 DATE —— 与 ISO 日期做字符串比较会让
   **2024 年后上市的新股整体被判"未上市"**(已修,但改装配代码时要记得)。*`list_date` 是股票上市日，不是池成员起始日；上市满 N 交易日一律用**完整交易日历**算，不能用采样窗口位置。*
2. **`alpha compute` 的输出已遮 universe**(遮罩外恒 NaN);拿去和未遮罩的第三方实现对拍会得到假差异。
3. **退化窗口必须精确判恒值**(`is_constant`):`Σw/n` 未必还原原值(0.4 非二进制精确) ⇒
   两遍法方差会得到 `1e-34 > 0` 的假方差,把无定义的相关系数算成有限值。
4. **比较门对 NaN 是严格传播**(返回 NaN),而参考仓的 `.astype(float)` 把 NaN 比较当假值(→0.0):
   需要后者时用 `to_float` **显式**包裹,**不要**为单个因子放松全局语义。
5. **源码改动一律走 edit/write 工具**:用 shell 重定向回写会把 UTF-8 中文写成 `?`(不可逆,实测踩过)。
6. `clippy`/`test` **不产出 release exe** —— 改完文案要 `build.py build --release` 才是你看的那份输出。

## 6. 扩库（从参考仓批量加因子；**现役 240 条**，2026-10-19 `alpha list --limit 1000` 实测：qlib158 95 / gtja191 85 / alpha101 36 / adata 17 / academic 7）

参考仓 `D:\Vibe trading\Vibe-Trading` 的 zoo 是**全量**（alpha101 102/gtja191 192/qlib158 155/academic 13），
且自带可用 venv ⇒ **用它的解释器跑它的实现**产金标（跨实现跨进程）。三步：

```
① 转录   python scripts\v2\质检\因子扩库转录.py --zoo qlib158     # 参考 compute() 的 AST → DSL 候选
② 金标   python scripts\v2\质检\因子扩库金标.py --zoo qlib158 --from-candidates <候选文件>
         # 确定性合成面板 + 参考 venv 产金标 + 维护 manifest(含按 zoo 清理)
③ 暖机   python scripts\v2\质检\暖机声明同步.py                   # min_warmup_bars ← 引擎推导值
# 定义追加：字节级写 zoo/*.jsonl(工作区脚本 _append_candidates.py 或 edit 工具)
# 验收：alpha check(0 invalid/0 warn) + cargo test(金标逐条) + 门禁
```

⚠️ 转录真相源是**参考代码**不是 `formula_latex`(代码≠论文公式);**自动转录 ≠ 正确** ——
金标对拍才是裁判,过不了的要么修转录要么登记例外,不许硬塞进库。
跳过并登记的原因:递归平滑(`_sma/_wma`)、`ind_neutralize`(无行业)、`observed_over`、`.notna/.fillna`。
