# 因子（alpha）系统的数据来源、许可与归属

> 本文件是 `scripts/md_tools/alpha/` 下**全部因子定义与金标**的归属正本。
> 分发本目录内容时**必须连同本文件一起保留**。

## 一、总原则

1. **手工按公式重写，不搬运代码。** 本目录的 `zoo/*.jsonl` 是**公式与元数据**，不是参考实现的源码；
   参考项目（`HKUDS/Vibe-Trading`）的 Python 模块**只用于跑跨实现对拍金标**，不作转译来源。
2. **只复现公式本身。** 论文/研报的正文、样例、图表、回测表格与绩效评述一律不复现。
3. **逐 zoo 保留归属**（见下）。公式属数学事实，但**引用与显示名必须按各 zoo 的要求保留**。
4. **本仓对元数据做了三处有意收紧**（与参考仓不同，属我们自己的口径，见 §三）。

## 二、逐 zoo 归属

### alpha101 —— Kakushadze 101 Formulaic Alphas（5 条纵切）
- 出处：Z. Kakushadze, *"101 Formulaic Alphas"*, 2015；arXiv: **1601.00991**；DOI 10.48550/arXiv.1601.00991。
- 论文以 arXiv 非独占分发许可发布；公式作为数学陈述被复现。
- **分发条件（照参考仓 `zoo/alpha101/LICENSE.md` 的口径）**：
  ① 每个因子的 docstring/`formula_latex` 保留 arXiv 引用；
  ② 保留显示名 **"Kakushadze 101 Formulaic Alphas"**；
  ③ 不引入该项目刻意回避的商标字符串。
- 本目录对应文件：`zoo/alpha101.jsonl`（`alpha101_001/005/011/041/054`）。

### gtja191 —— 国泰君安 191 alpha 研报（10 条纵切）
- 出处：国泰君安证券研究报告《基于短周期价量特征的多因子选股体系》（2017-06-15）；作者 **Li Chen / Liu Fubing**。
- **只复现 191 条公式**；正文、示例、IS/OOS 表与图表一律不复现。
- 算子替换按参考仓文档化口径沿用，并逐条记在因子 `notes`：
  `SMA` → 递归指数平滑、`WMA` → `decay_linear`、`REGBETA/REGRESI`/`FILTER`/`SUMIF`/`HIGHDAY`/`LOWDAY` 按各因子 notes 说明。
- 引用建议：引用上述研报并标注显示名 **"GTJA Alpha 191"**。
- 本目录对应文件：`zoo/gtja191.jsonl`（`gtja191_001/005/017/042/080/101/130/150/175/191`）。

### qlib158 —— Microsoft Qlib Alpha158（5 条纵切）
- 上游：<https://github.com/microsoft/qlib>，pin commit **`d5379c520f66a39953bad76234a7019a72796fd0`**，
  路径 `qlib/contrib/data/handler.py`（`class Alpha158`）与 `qlib/contrib/data/loader.py`（`class Alpha158DL`）。
- 许可：**Apache License 2.0**；Copyright (c) Microsoft Corporation. All rights reserved.
- Apache-2.0 §4 合规：① 随附许可副本（上游 `LICENSE`）；② **显著标注已修改**；③ 保留声明。
  **已修改说明**：本仓只取其"选了哪些特征 + 规范短名"，公式按本仓算子面**重写**（无源码复制），
  并将元数据改为本仓口径（精确 `columns_required`、本仓暖机口径、`universe=ashare`）。
- ⚠️ 上游仓库根目录**没有** `NOTICE` 文件（参考仓曾用 `gh api` 对上述 commit 核实并留档）；
  故此处无上游 NOTICE 行可复现，仅记该事实以提供稳定的归属面。
- 本目录对应文件：`zoo/qlib158.jsonl`（`qlib158_corr10/kmid/ma5/std20/vsumd20`）。

### academic —— 学术因子（3 条纵切）
- **上游无许可**（均为公开发表的学术论文定义），逐条标注原始文献：
  - `academic_carhart_mom`：Carhart, M. M. (1997), *On persistence in mutual fund performance*, JF 52(1) 57-82。
  - `academic_mkt_rf`：Sharpe, W. F. (1964), *Capital Asset Prices*, JF 19(3) 425-442。
  - `academic_smb`：Fama, E. F. & French, K. R. (1993), *Common risk factors in the returns on stocks and bonds*, JFE 33(1) 3-56。
- ⚠️ **这三个因子都是"价格代理"，不是原始学术因子**：原始定义依赖市值/账面价值等本仓 OHLCV 面板没有的数据。
  引用原文时必须**同时声明代理口径**（参考仓在其 `zoo/academic/LICENSE.md` 里作同样声明）。
- 因子定义本身不可版权化；本仓仅复现其数学形式。

### 金标（S4 落地，`scripts/v2/质检/因子金标/`）
- 来源：`HKUDS/Vibe-Trading`@**`9a27a6e7`**，`agent/tests/factors/fixtures/goldens/`（23 个 CSV），
  输入面板生成器抄自其 `agent/tests/factors/test_alpha101_samples.py:39-78`（`np.random.RandomState(42)`、30 行 × 5 标的）。
- 上游许可：**MIT License**，Copyright (c) 2026 Vibe-Trading Contributors。
- 随本仓分发时须保留 MIT 版权声明与来源（仓 + commit + 路径）。金标只作数值对拍，不参与产品逻辑。

## 三、本仓相对参考仓的三处有意收紧（我们自己的口径，非上游要求）

| # | 项 | 参考仓 | 本仓 | 为什么 |
|:--|:--|:--|:--|:--|
| 1 | `columns_required` | "至少需要"（实测 `alpha101_041` 多报了未使用的 `close`） | **精确覆盖**（少报/多报都判错） | 多报会掩盖"公式改了但元数据没跟上"，而缺列会让形状悄悄错 |
| 2 | `min_warmup_bars` | 手填值（实测与推导值有 ±1~3 出入：`gtja191_005` 13 vs 10、`academic_carhart_mom` 252 vs 252、`qlib158_vsumd20` 20 vs 20） | **前导 NaN 根数**（= 首个有效值的 0 基下标），由算子窗口递归**推导**；声明值与推导值不一致只 **WARN** | 引擎从不用声明值做正确性判断；声明值只作文档，避免"手填数字被当成保证" |
| 3 | `universe` / `frequency` | `equity_us`/`equity_cn`/`1D`/`1d` 等 | `ashare` / `day`；其余值 **fail-closed 报未实现** | 本仓 A 股与加密强制隔离，未实现的值不得静默跳过 |

### 另一处口径差异（已知、已登记）
本仓 DSL 的 `/` 走 `safe_div`（`a / (b + eps·sign(b))`，`eps = 1e-12`），
参考实现部分位置用**普通除法**（如 `... / 10.0`、`/ 3.0`）。
相对差约 **1e-13**，落在金标对拍容差（`rtol=1e-6`）内 —— 但**必须在对拍记录里登记为已知例外**，不得默默放过。
