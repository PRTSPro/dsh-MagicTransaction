# 加密策略库索引（`apps\strategy\examples\crypto\`）

> **2026-11-22 重构：按「家族」分目录** —— 一类策略一个家族目录，**家族根 = 正式注册版本**，
> **`versions\` = 迭代版本**，`_retired\` = 退役（反面证据）。
> 正式版必须带**机器可读声明** `<name>.spec.json`（逻辑 / 入场 / 出场 / 参数）。
>
> 当前规模（2026-12-29 实测）：**11 家族 / 25 正式 + 22 迭代** + `_retired\` 21 支（另有 `magic\versions\20261109\` 1 个历史嵌套目录不计）。
> 口径正本：`.agents\docs\策略研发方法论.md` §9 + `apps\strategy\layout.py` 头部。

## 0. 目录约定（位置即身份 · 单一真相 = `apps\strategy\layout.py`）

| 位置 | 身份 | 含义 |
|:--|:--|:--|
| `crypto\<家族>\<name>.py` | **正式注册（FORMAL）** | 可部署、可进准入；**必须有 `.spec.json`** |
| `crypto\<家族>\versions\<name>.py` | **迭代（VERSION）** | 研究/变体/参数探索；**不许自称 registered**（判红） |
| `crypto\_retired\<name>.py` | 退役（RETIRED） | 归档保留、不参与解析与门禁扫描 |
| `crypto\<name>.py` | 扁平遗留（LEGACY） | 迁移前形态；**crypto 已清零，新增即判红**（ashare/fut 待迁只 WARN） |

- **解析**：`layout.find(name, domain="crypto")` **递归**找、`_retired` 不参与、0/多命中 fail-closed。
  部署/监测/工具链一律走它，别再拼 `examples\crypto\<name>.py` 这种扁平路径。
- **声明**：同目录 `<name>.spec.json`，必填 `logic`（≥30 字，写**经济机制**）/ `entry` / `exit` / `params`；
  `params` 的**键集与默认值**必须与 `CONFIG["params"]` 一一对应（漏声明、幽灵旋钮、默认值不一致都判红）；
  推荐 `registration`（strategy/status/date/**code_sha256**/note）/ `data` / `risk` / `monitor` / `notes`。
- 🔴 **为什么声明放 sidecar 而不写进 `.py`**：策略文件 sha256 是**准入证据的绑定键**
  （`apps\live_crypto\admission.py::find_run` 只认 `run.json.strategy_sha256 == 当前文件 sha`）。
  改 `.py` 任何字节（含注释）会让线上策略的准入证据立刻失效；**移动文件不改字节 ⇒ sha 不变 ⇒ 证据继续有效**。
  ⇒ 迁移/重排**只挪不改**。
- **参数可调**：必要参数全部放 `CONFIG["params"]`，用 `--params`（`params_override`）调，别复制文件做变体；
  门禁「策略死参数」盯「声明了没人读」；SQL 里暂时未参数化的裸数字（如布林 `2 * sd20` 的 `2`）由
  `layout.unparameterized_sql_numbers` **只列清单、不判红**（逐轮收编）。
- **判据（能变红）**：门禁第 86 域「策略库布局」`%PY% scripts\v2\质检\策略库布局.py --json`（L1~L5 + `--self-test` 7 例）；
  回归 `apps\strategy\tests\test_layout.py`（35 例）→ `cd apps && python -m strategy tests` 或 `python tests\run_all.py --only layout`。

## 1. 🔴 硬约束：策略必须「运行期自包含」（老板 2026-11-02 定）

> 原话：「所有策略必须自包含，不允许对其他策略有依赖 …… 这个策略我以后是要部署上线的，
> 你对其他策略有依赖，那怎么把其他策略一起部署上线呢？」

**判据一句话**：把这个 `.py` 单独拷到**任意目录**，`--strategy <它>` 必须跑出**逐位相同**的结果。

- **禁止（运行期）**：`import` / `from … import`（含包内相对导入）、裸 `open()` / `.read_text()` / `.read_csv()`、`__file__` 定位。
  理由：`远端实盘.py deploy-strategy` 只往容器传**单个 .py**。
- **允许（构建期）**：`apps\strategy\compose.py` 从腿文件**生成**组合策略；腿的 SQL 被**逐字内联**进产物 ⇒ 产物仍自包含。
- **判据**：门禁「策略契约」域 `scripts\v2\策略契约\契约门禁.py::judge_selfcontained`（AST 扫 `examples/**/*.py`，自证 5 例）。
  ⚠️ 它**不扫 SQL 字符串** —— 用 `read_parquet('{path}')` 读外部文件目前**抓不到**（`crypto_lsr_*` 三支即此形态，见 §7）。

## 2. 状态口径 · 基线口径

**状态口径**：🟢 定稿（实测通过、参数已冻结）/ 🟡 可用或注册留档（有实测但未定稿 / 有条件）/ 🔬 研究变体 /
❌ 已证伪（保留作反面证据）/ 📖 框架示例 / **待复核**（旧索引未登记状态，本轮不臆断，按 NOTES / 最新 run 复核后补）。
所有数字均为**引擎实测**（真实资金费 + 贴近实盘成本），逐条口径见 `报告\回测\<策略名>\NOTES.md`（**存量缺口：`lsr\` 三支 / `magic\crypto_magic_r5e` / `b2\crypto_b2_reversal` 尚无 NOTES，已在 §7 点名；"正式注册必须写 NOTES"从新增起生效，存量按缺口登记逐步补**）。

**基线口径（老板 2026-10-26 定）**：**主流层 6 币成交额加权**（BTC/ETH/SOL/BNB/XRP/BCH，时变权重、t-1 权重乘 t 收益）；
合格线 alpha / 超额一律对这条基线算，旧口径（同池等权 / BTC）保留作对照、**不再作为合格线**。
权重实测 BTC 48.7% / ETH 34.8% / SOL 9.9% / XRP 4.2% / BNB 1.8% / BCH 0.6%（三个免 key 市值源全不可用 ⇒
老板明确接受成交额加权作为长期口径）。数据 `报告\元数据\crypto\baseline_majors_daily.parquet` ·
脚本 `工作区\加密基线_20261026\基线构造.py`。
⚠️ 部署准入（`apps\live_crypto\admission.py`）目前仍按 **同池等权** 算 beta 中性 alpha（`ALPHA_BASIS="same_pool_equal_weight"`）——
两把尺子的统一是待办（见 `工作区\策略流程体系_20261122\` 报告 P0-1），读数时**必须写明对哪条基线**。

## 3. 家族索引（11 家族 / **25 正式 + 22 迭代**；2026-11-22 review：净归档 10 支 + 拉回 3 支 LSR 待改造）

### 3.1 `magic\` —— 多腿组合（9：7 正式 / 2 迭代；r1 / r5c / r5f 已归档）

| 文件 | 结论 | 一句话逻辑 | 关键实测（摘） | 声明 |
|:--|:--|:--|:--|:--|
| `crypto_magic_r1_b.py` | 🟢 定稿（2026-10-27 注册，方案B 静态预算） | R1 信号一字不改，只改资金分配：下轨 6.25%/笔、上轨 7.5%/笔、恐慌两腿杠杆 2x 名义 0.45 | +1119.37% / 2.210 / MDD −26.64%；强平 4→2；MDD 超线 6.2pct（老板接受满配） | 见 spec |
| `crypto_magic_r3.py` | 🟢 在役候选（2026-10-31，v8 定稿） | 四腿：R1 三腿 + 熊市反弹衰竭做空腿（4h 事件投影 5m、prio=−100）；总名义 ≤1.0×、分腿独立槽位 | v8：+448.35% / 2.600 / MDD −13.71%，**三线全过**；做空腿增量 +83.6pp；IS 2.9999 → OOS 2.1320 | 见 spec |
| `crypto_magic_r4b.py` | 🟡 注册留档（2026-11-02 老板口述配置） | = r4 信号/调度不改，只改每腿保证金与杠杆（sh 15%×2x / lb 10%×3x / panic 10%×1x / ub 5%×1x） | +2766.6% / 1.903 / **MDD −56.15%**（20.41% 预算的 2.75 倍 ⇒ 不合格）；lb 3x→2x 对照 MDD 12.00% ⇒ **3x 只增加爆仓** | 见 spec |
| `crypto_magic_r5.py` | 🟡 正式注册（2026-11-03 老板批准版本B） | 四腿全部 3x 的版本 B | 见 NOTES 与最新 run | 见 spec |
| `crypto_magic_r5d.py` | 🟡 注册留档（2026-11-08 老板拍板） | = r5c 只改两处：panic 腿延迟 2 根 15m 入场 + 第 12 根 15m 仍亏则平仓（走 manage，须 `--crypto-anchor prev`） | +4489.55% / 2.918 / MDD −18.63%，三线全过；但滚动 10 窗 6:4、延迟 0/1/2/3 非单调 ⇒ **判过拟合，风险未消除** | 见 spec |
| `crypto_magic_r5e.py` | **在役**（实盘主策略）· **待补 NOTES** | = R5D + E1 入场闸 + lb 5x + 拆止损 | 最新 run `20261117_162220_20260101-20261116_full`；**缺 NOTES 是本库最扎眼的证据缺口**（见 §7） | 见 spec |
| `crypto_magic_w77_a2.py` | 🟢 **正式 v2 4h 上线候选件（2026-12-29 老板裁决）** | W69 G1 的 W77 A2 版：4h-only manage（剔除 23:59:59 日结钩子）+ trim_at=4.0%、trim_frac=1/3；W63 M2 explicit-leg 4h（iso/r5 显式腿）+ 300USDT 保守精度闸（45U/槽）；sha `4862f991…` 与 G1 锁定件 f0dda7c7… 并存（G1 原件不动） | 四窗 capital=300：full +2331.64% / 3.2620 / MDD 14.44%；IS +701.41% / 3.2326 / 14.44%；OOS +206.13% / 3.3731 / 13.18%；2022 +4520.03% / 2.5867 / 17.31%；16/16 verdict 合格；相对 G1 全面略弱（去日结的代价，W77） | ✅ `crypto_magic_w77_a2.spec.json`；四窗 run `报告\回测\crypto_magic_w77_a2\` |
| `versions\crypto_magic_r2.py` | 待复核 | 迭代版；⚠️ docstring 首行仍写 R1 | 旧窗口读数见 `报告\回测` | — |
| `versions\crypto_magic_r4.py` | 迭代（**生成文件，勿手改**） | `compose.py` 组合产物（腿内联） | 自包含实测逐位相同（2026-11-02） | — |

### 3.2 `boll\` —— 布林带单腿（2 正式 / 1 归档）

| 文件 | 结论 | 一句话逻辑 | 关键实测（摘） | 声明 |
|:--|:--|:--|:--|:--|
| `crypto_boll_lb_4h.py` | 🟢 定稿（2026-10-26 注册） | `(MA20−2×STD20)/close ≥ 1.05` 买入；收盘回到 MA20 上方平仓 | +378.5% / 年化 +77.9% / 夏普 1.58 / MDD −23.6% / alpha 同池 +61.9%；胜率 80.0%；⚠️ MDD 未达线、未做六段验证；`hold_bars/cap/sl` 三参数失效 | ✅ `crypto_boll_lb_4h.spec.json` |
| ~~`crypto_boll_ub_4h.py`~~ | ⛔ **2026-11-22 归档**（同池过、**BTC 中性 α 12.33% 差 0.24pp**、t=1.57、无 NOTES、`cap` 死参数） | `(MA20+2×STD20)/close ≤ 0.95` 追涨；最近 3 根内有触发就继续持有 | 同版 run 1002d 1.0046 / 10.12% / 同池 α 13.80% / **BTC α 12.33%** | → `_retired\`（见 `.ARCHIVE.md`） |
| `crypto_boll_ub_4h_v2.py` | 🟢 定稿候选（2026-10-26 优化） | v1 入场 + 出场改「满 4 根或跌破 MA20」+ 池宽闸（close>MA50 占比 ≥0.20）+ 量能过滤（≥3×60 均额） | +70.50% / 1.338 / MDD −11.87%，强平 0；六段 5/6 正；组合按等权（优化权重 OOS 更差） | ✅ |

### 3.3 `panic_rev\` —— 恐慌反转（3 正式 / 1 归档）

| 文件 | 结论 | 一句话逻辑 | 关键实测（摘） | 声明 |
|:--|:--|:--|:--|:--|
| `crypto_panic_4h.py` | 🟢 定稿（2026-10-25 注册） | 4h 单根跌≥8%（或 3 根累计≥12%）→ 次根开盘买，持 3 根（12h）平仓；倒数波动权重、无止损 | +101.5% / 1.57 / MDD −16.5%；六段 5/6 正；与 1m 版相关 −0.049，组合夏普 2.57 | ✅ |
| `crypto_panic_rev_1m_2layer.py` | 🟢 定稿（2026-10-25 注册） | 1m 数据/1m 成交：5m 网格跌 1.5%/2% + 10 分钟窗 + 布林(120×5m) 2σ → 次根 1m 买；12% 灾变止损、60 分钟时间出场；两层 80/20 | 六段拼净值 +137.45% / 1.958 / MDD −10.37%；分年全正；⚠️ 2.2x 跳空尾部未覆盖 | ✅ |
| `crypto_panic_rev_5m.py` | 🟡 可用（三线达标、上线前置件未完成） | A 股恐慌反转 5m 移植：单根跌≥2% 且 close ≤ MA120−2σ；非对称出场（−3% 砍 / +2% 后回撤 1.5% 追踪 / 12 根到期）；40 只 PIT 池、weight 0.15×6 槽 | 1.25x 档：+207.54% / 1.885 / MDD 18.43%；alpha 对 BTC +58.06%；资金上限 ≈1.6 万 U；⚠️ 5m 数据 39/40 只停在 2026-10-18 ⇒ 现阶段只能回测 | ✅ |
| ~~`crypto_panic_rev_5m_2layer.py`~~ | ⛔ **2026-11-22 归档**（MDD 32.98% 超线 12.57pp + 声明保证金 100% vs 实测 128.9%） | 同 5m 内核，池切主流层（5x/40% 保证金）与山寨层（3x/60%），两层各自参数与并发（2/4 槽） | 同版 run 1002d 1.7368 / **MDD 32.98%** / 同池 α 117.59%；兑现率 0.934 ok | → `_retired\`（见 `.ARCHIVE.md`） |

### 3.4 `bear_rally_fade\` —— 熊市反弹衰竭做空（1 正式 + 1 迭代；d1 / 2x 已归档）

| 文件 | 结论 | 一句话逻辑 | 关键实测（摘） | 声明 |
|:--|:--|:--|:--|:--|
| `crypto_bear_rally_fade_4h.py` | 🟢 在役（2026-10-31 老板定档） | 同一事件逻辑（30 根 4h ≈ 5 日），止损 20%（4h 尺度 15% 太紧）、止盈 5%、最长 120 根；杠杆分档 qv20≥2 亿 2x / 其余 1x | +405.63% / 1.414 / **MDD −23.85%**（破线 3.4pp，老板明示接受「用回撤换收益」）；对照 frac7.5% = +275.86% / 1.402 / −19.53% | ✅ |
| ~~`crypto_bear_rally_fade_4h_d1_2x.py`~~ | ⛔ **2026-11-22 归档**（MDD 41.53% = 线 2.03 倍；真实账户保证金峰值 **142.5%** 必强平；杠杆双同义键；声明止损不生效） | 同骨架 + D1 广度闸（`bear_breadth≥0.55`）；2x 定档：止盈 12%/止损 20%/最长 40 根/单笔 10%×cap10 | 全窗 1779d 1.29 / **41.53%** / 同池 α 110.97%；2024 段夏普 0.665 | → `_retired\`（见 `.ARCHIVE.md`） |
| `versions\crypto_bear_rally_fade_1h.py` | 待复核（研发版） | 同事件的 1h 版（频率迁移研究） | 见 `报告\回测` | — |

### 3.5 `trend_daily\` —— 日线趋势跟踪（1 正式 + 2 迭代；v3 / sw_prio1 已归档）

| 文件 | 结论 | 一句话逻辑 | 关键实测（摘） | 声明 |
|:--|:--|:--|:--|:--|
| `crypto_trend_daily.py` | 🟡 可用（2026-10-16 池修复后） | 日线时序动量（5 窗口投票 15/20/25/30/35）、流动性前 20 每 30 天重排、多空双向 + 波动率目标、MA100 市场闸门 | 引擎 +129.69% / 0.9382 / MDD −31.9%；修掉「池 forward-fill 只置 1 不置 0 ⇒ in_pool 单调累积」（夏普 0.7447→0.9382）；仍受 funding 广度限制 | ✅ |
| `versions\crypto_sw_prio0.py` | 🔴 未通过（MDD 27%） | 同 prio1 但 `short_priority=0` | IS 夏普 1.5490（最高）但 MDD 27.06%；OOS 1.9692 / 25.53% ⇒ 两段 MDD 都破线 | — |
| `versions\crypto_trend_daily_v2.py` | ❌ 已证伪（保留作反面证据） | v1 + `score_pow=1.3` + `short_lev=1.5` | IS +20.77% / 0.4762 / 30.74%（比基线差）；OOS 2.3916 / 21.97% ⇒ **全窗调参的反面样本** | — |

### 3.6 `lsr\` —— 多空比台阶反转（5 正式 · **2026-11-22 拉回保留 + 2026-12-02 acd 系补登记**）

> 三支曾按首轮 review 归档，**老板当日 12:20 令「几个 lsr 策略拉回来，但是带着说明，这几个我准备后续改造迭代」**
> ⇒ 已回到 `lsr\` 正式位（`.py` 字节未变、spec `status` 恢复 `registered`）。
> 逐支 review 记录见 `lsr\crypto_lsr_<名>.REVIEW.md`（保留当时的核查与问题清单）。
>
> 🔴 **2026-12-02 补登记**：`crypto_lsr_acd_1h` / `crypto_lsr_acd_4h` 两支此前**只存在于工作树、从未入库、本 README 也没登记**
> （本轮注册 `acd_4h` 时发现并一并补齐）。`acd_4h` 由 `versions/` 升为**家族根正式版**（spec `status=registered`，
> 老板 2026-12-02 令「换我之前完善的最新的 lsr4h 策略」）；父版 `acd_1h` 保持不动、不覆盖。

| 文件 | 状态 | 一句话逻辑 | 关键实测（摘） | 改造前禁止 |
|:--|:--|:--|:--|:--|
| `crypto_lsr_step_reversal_1h.py` | 🟡 保留待改造 | 永续账户数多空比处一年滚动分位 ≥0.90/≤0.10 时反向开仓；持有 6 根、分位回到 0.55/0.45 平仓、3.5×ATR14 止损、最长 72 根 | 全窗 1782d 夏普 1.2538 / MDD 17.86% / 同池 α 32.07% | 不可部署（外部 parquet） |
| `crypto_lsr_step_wide_stop_1h.py` | 🟡 保留待改造 | 同信号 + 宽止损（6.0×ATR）+ 停手期变体 | 1.2145 / 15.36% / α 28.02% | 同上 |
| `crypto_lsr_hyst_pnl_exit_1h.py` | 🟡 保留待改造 | 多空非对称 + 盈亏切换出场变体 | 1.3410 / **28.09%** / α 44.65%；54 拒单 ⇒ 读数不完整 | 同上 + MDD 破线 |
| `crypto_lsr_acd_1h.py` | ✅ 正式（2026-11-28 注册） | ACD = ATR 量纲修正 + 空头三道闸；多空比滞回状态机（1h），weight 0.10 / leverage 2.0 | 全周期 +1,020.76% / 夏普 1.618 / MDD −21.72%（**不合格**，已被 4h 版取代） | 不可部署（外部 parquet） |
| `crypto_lsr_acd_4h.py` | ✅ **正式（2026-12-02 由 `versions/` 升级）** | 同信号状态机换 4h 并按频率重标参数（分位窗 300 根、ATR 2.5×≈5.9%、lag 6 根、多头进场 0.15） | 全周期 **+1,742.41% / 夏普 2.017 / MDD −17.90%**；16 窗样本外固定主推 +718.6% / 2.139 / −17.64% | 不可部署（外部 parquet + `DEF-20261129-02`） |
| `crypto_lsr_acd_4h_ex1.py` | ✅ **正式（2026-12-03 注册）** | 父版 `acd_4h` 同代码同参数、同 10 币宇宙；唯一差异 = 信号表为「10 币 + 每季停用 edge 最差 1 币的新开仓」版本（季度重生成，见 NOTES §6） | 全窗 **+1,344.58% / 夏普 2.099 / MDD −16.80%**；IS(2022-2025) 2.103 / 16.80%；OOS(2026) +53.3% / 2.146 / −11.81% | 不可部署（外部 parquet + `DEF-20261129-02`；且需季度重生成信号表） |

**改造清单（三支共同）**：① 把信号表内联进策略（去掉 `_state\LSR信号\*.parquet` 依赖）② 把分位/平仓/持有/ATR 等
逻辑参数搬进 `CONFIG["params"]`（现在全在 `工作区\研究工场_多币赛道_20261119\_export_signals.py`）③ 补 NOTES、
用改造后字节重跑取同版证据。研究结论仍有效：`报告\策略研发\LSR策略注册清单_20261120.md`。

### 3.7 其它家族（单支/示例）

| 文件 | 结论 | 一句话逻辑 | 关键实测（摘） | 声明 |
|:--|:--|:--|:--|:--|
| `hw\versions\crypto_hw15_surge_mom.py` | 待复核（生产模式 2026-11-02 研发） | 15m 极端上涨冲击的动量延续 | 见 `报告\回测` | — |
| `hw\versions\crypto_hw15_surge_mom_p102.py` | 待复核 | 第一轮 P1 的 102 只数据完备池版本 | 见 `报告\回测` | — |
| `hw\versions\crypto_hw15_tod_session.py` | 待复核 | 15m 美盘时段（UTC 20:00-22:00）日内动量 | 见 `报告\回测` | — |
| `hw\versions\crypto_hw1m_tp.py` | 待复核 | 1m 目标涨幅止盈 + 定长持有 | 见 `报告\回测` | — |
| `intraday\versions\crypto_btc_intraday_5m.py` | 🔴 未通过长周期验证（勿用） | BTC 单标的 5m：单根跌≥1% → 次根开盘买；6σ 波动止损、40 根、日 +10% 收手（从不触发） | 2.75 年 +15.70%，**但 7 年 −41.92% / 回撤 63.84% / 4 次强平**（同期 BTC +747%）⇒ 信号长周期不成立；空侧三年全亏 | — |
| `rev\versions\crypto_rev_sig_5m.py` | 🔬 研究变体 | 反转纯信号驱动版（无 manage） | 见 `报告_空头研究_20261007.md` | — |
| `demo\versions\crypto_manage_demo.py` | 📖 框架示例 | manage 两遍路径 + 双向止损（活文档） | 3 个月 3 标的：converged=True / manage_rejects 0 | — |
| `demo\versions\crypto_momentum.py` | 📖 框架示例 | 两域语义差异的活文档（加密目标方向协议） | — | — |

### 3.8 `funding_carry\` —— 资金费 carry 多空（1 正式 · 2026-11-26 注册后**搁置**）

| 文件 | 结论 | 一句话逻辑 | 关键实测（摘） | 声明 |
|:--|:--|:--|:--|:--|
| `crypto_carry_dwell_4h.py` | 🟡 注册留档（老板 2026-11-26 令「注册成正式策略然后放到一边」） | 做多资金费最便宜 5 只、做空最贵 5 只；租金 `rent=funding_last` → `ewm(span12)` → 反向分位 + 驻留闸（近 4 根反复进榜加分）；进 5 出 10、tiered、逐 bar 贴目标 | 4h 全窗（funding=live）：**+143.53%** / 年化 +24.08% / MDD −29.88% / 夏普 0.6906；dev +64.66%（年化 +18.08%）/ OOS +45.75%（年化 +22.86%）；费用 99,134.77、兑现率 0.7779、资金费净收 **−309,094**（funding_annualized −38.2%）⇒ **收益主腿是资金费，不是价格 alpha** | ✅ `crypto_carry_dwell_4h.spec.json` |

> ⚠️ **不许当价格腿 alpha 用**：研究层三腿分解 OOS 价格腿扣成本 ≈ +0.9%/年、资金费腿 +58.83%/年；
> 与 `_retired\crypto_funding_carry_1h.py` 同族（横截面 ρ 0.8885，贴 0.90 换皮线）。登记目的是留档与对照。

## 4. 三条全局硬结论（选策略前先读）

1. **做空侧在 1m~5m 无 alpha**：5 次独立证伪（通道突破 / brk_down / 轨到轨+开口放大 / 挤压突破 / 受控镜像
   `short = −long − 2×成本` 逐行精确成立）。**唯一能做空且有正收益的是资金费套利**（结构性溢价，不是猜方向）。
2. **10x 不是收益放大器，是保证金效率**：同名义敞口下 1x 与 10x 盈亏相同；10x 的真实作用是**少占保证金 + 多一条强平死法**。
   收益来自**名义敞口**（`size_fraction × leverage`），那是加风险。敞口阶梯实测：名义 15% → +6.91% / 100% → +47.38% /
   **250% → +115.80%（回撤 13.3%）** / 500% → 回撤 49% + 强平 / 1000% → 全部拒单。
3. **成本与频次是两把锁**：扣 12bp 往返后，价格形态类信号毛 edge 普遍 ≈0（布林带单独用、挤压突破、动量突破全部如此）；
   能活下来的只有「**稀有事件 + 波动率归一化过滤**」（急跌 / 强平瀑布）与「**结构性溢价**」（资金费）。

## 5. 归档（`_retired\` 21 支：2026-10-20 的 11 支 + 2026-11-22 review 净归档 10 支；另有 3 支 LSR 当日拉回）与统一窗口结论

- **2026-10-20 归档 11 个**（老板令「把跑不通的删掉」；归档不是硬删，`git mv` 可恢复，逐条根因见 `_retired\README.md`）：
  `b2_dual_5m`（内存 308 万行超限）、`scalp_bracket_wide_5m`（1707 万行 > 1500 万）、`funding_carry_1h` /
  `funding_neutral` / `scalp_bracket_5m` / `scalp_dip_bounce` / `scalp_dual_lev_1m` / `scalp_dual_lev_5m` /
  `short_vol15m`（funding 覆盖不足）、**`funding_short`**（🔴 **池前视**）、`rev_dual_5m`（20 分钟超时，原因未查明）。
- 🔴 `funding_short` 的来龙去脉：归档前 +95.67% / 夏普 1.4718 跑的是**显式 193 只池**；按当前 CONFIG 全池 528 只
  同窗口 = **−95.74% / −1.9549 / MDD 97.36%**（差 191pct，唯一实质变量 = 池宽）⇒ 老板 10-22 裁定「不要留」。
  **「三项全过」是池前视的产物，不是策略能力**。
- ⚠️ `crypto_short_vol15m` 是 `frac` 列契约的唯一现场样本（`tests\test_backtest_cli.py` F5 用例），**别删**。
- **统一窗口（2024-02-01~2026-10-18）**能跑通的 6 个：`trend_daily` / `btc_intraday_5m` / `b2_reversal` /
  `manage_demo` / `momentum` / `rev_sig_5m`，按 2026-10-16 合格线**合格 0 个**（trend_daily 只卡 MDD 22.64%）。
- 旧表里的「关键实测」若来自研究层/旧窗口，**不能与统一窗口引擎口径直接比**。

## 5b. 2026-11-22 策略 review 归档（净 10 支：首轮 10 → 拉回 3 支 LSR → 补归档 3 支）

老板 2026-11-22 令：「对策略的实际绩效和代码实现进行核查，有问题的策略直接归档，归档要附带详细的问题描述」；
同日 12:20 追加：「几个 lsr 策略拉回来，但是带着说明，这几个我准备后续改造迭代；其他的按照你推荐的来」。
判据 = `工作区\策略review_20261122\_criteria.md`（三线 + 证据有效性 5 条 + 实现 C1~C10）。
归档 = move 到 `_retired\`（**不改字节**，sha 仍可追溯）+ 同名 `.spec.json`（status→retired）+ `<name>.ARCHIVE.md`。

| 策略 | 一句话根因 |
|:--|:--|
| `crypto_magic_r1` | MDD 21.94% 破线 + 无同版 run + 已被 `r1_b` 覆盖 |
| `crypto_magic_r5c` | 正式目录零 run；读数出自旧引擎/工作区二手产物；自认过拟合 |
| `crypto_magic_r5f` | 零 run、无报告目录；docstring 抄成 r5e；头注「只差 name」不成立 |
| `crypto_b2_reversal` | 三线全破（−0.3153 / 51.67% / −10.34%）+ 出场机制框架洞（拒单后仓位永不平，BEAMX 696 天 −86%） |
| `crypto_trend_daily_v3` | 注册 sha 在 140 个 run 里 0 命中；现行全窗 MDD 42.76%；隐藏旋钮 `mom_sig_win` |
| `crypto_sw_prio1` | 全窗 MDD 30.95% + `leverage`/`lev` 双同义键 + 无 NOTES |
| `crypto_bear_rally_fade_d1` | 全窗 MDD 42.25% + 声明的 15% 止损实测永不触发 + 声明默认无任何 run |
| `crypto_panic_rev_5m_2layer` | MDD 32.98%（超线 12.57pp）+ 声明保证金 100% vs 实测 128.9% |
| `crypto_bear_rally_fade_4h_d1_2x` | MDD 41.53%（线 2.03 倍）+ 保证金峰值 142.5% + 杠杆双同义键 + 声明止损不生效 |
| `crypto_boll_ub_4h` | BTC 中性 alpha 12.33%（差 0.24pp，t=1.57）+ 无 NOTES + `cap` 死参数（已被 v2 取代） |

> **三支 LSR 例外**：曾于本轮归档，老板 12:20 令拉回保留（准备后续改造迭代）⇒ 现位于 `lsr\`（正式位）、
> spec `status=registered`、review 记录改名 `lsr\crypto_lsr_*.REVIEW.md`；改造完成前**不得上线/部署**。
>
> 正式位现有 16 支：6 支 FIX（`r3`/`r5`/`r5d`/`boll_ub_v2`/`panic_4h`/`panic_rev_5m`）、
> 7 支「保留 + 带说明」（`r1_b`/`r4b`/`r5e`/`boll_lb`/`bear_4h`/`trend_daily`/`panic_rev_1m_2layer`，
> 说明写在各自 `.spec.json` 的 `registration.note`：为什么留、还欠什么、什么条件下才归档）、
> 3 支 LSR 待改造。清单与读数见 `工作区\策略review_20261122\策略review报告_20261122.md`。

## 6. 新增 / 升降级 / 下线怎么走

1. **新家族**：建 `crypto\<家族>\`；正式版放**家族根**，同时写 `<name>.spec.json`（照抄 `boll\crypto_boll_lb_4h.spec.json` 模板）、
   在本 README 加一行、在 `报告\回测\<name>\NOTES.md` 写结论与未决项。
2. **迭代**：放 `crypto\<家族>\versions\`（**不要**在根目录拉变体）；同骨架变体必须各自带 `CONFIG["live"]` 块
   （2026-11-17 事故：复制父文件漏 `live.symbols` ⇒ 每轮 `UNSUPPORTED_UNIVERSE`）。
3. **升正式**：`git mv versions\<name>.py <家族>\<name>.py`（**只挪不改字节**）→ 改 `registration.status/date/code_sha256` →
   README 行 → 跑 `策略库布局.py --json` + `test_layout.py` → 部署前走 `deploy-strategy` 四道闸（G1 契约 / G2 准入 / G3 周期 / G4 窗口 parity）。
4. **下线**：`git mv` 到 `_retired\` + 改 `registration.status="retired"` + README 标 ❌ + 保留证据（不硬删）。
5. **判据一条命令**：`%PY% scripts\v2\质检\策略库布局.py --json`（门禁「策略库布局」，L1~L5）。

## 7. 已知瑕疵（待修 / 已登记）

- ~~`crypto_magic_r5f.py` docstring 抄成 r5e~~（**已随归档消失**，见 `_retired/...RCHIVE.md`）。
- `versions\crypto_magic_r2.py` docstring 首行仍写「Magic R1…」；`versions\crypto_sw_prio0.py` 仍写「crypto_trend_daily.py…」（`sw_prio1` 已归档）。
- `crypto_magic_r5e`（在役实盘主策略）**无 NOTES.md**（仍未补）。
- 🔴 `judge_selfcontained` 目前只扫 AST import / open / `__file__`、**不扫 SQL 字符串与路径常量** ——
  LSR 三支正是因此长期「门禁绿但不可部署」，2026-11-22 已按实现问题归档；判据盲区仍待修。
- 旧索引状态未登记的 15 支本轮标「待复核」，**别把「待复核」当通过**；口径见 `工作区\策略流程体系_20261122\` 报告 P0-3。

## 8. 相关台账与报告

- 台账：`报告\回测\<策略名>\NOTES.md`（结论 + 判据 + 未决项）· `报告\回测\<策略名>\<run>\metrics.json`
- 交付读数：`cd apps && python -m strategy verdict --run <run 目录> --md`（三条线 + 超额 + beta 中性 alpha + caveats）
- 报告：`工作区\加密剥头皮_20261007\报告_*.md`（布林四用法 / 括号剥头皮 / 资金费套利 / 空头研究 / 10x 双向）·
  `报告\策略研发\LSR策略注册清单_20261120.md` · `报告\策略研发\加密策略研发与回测口径手册_20261026.md`
- 复现脚本：`工作区\加密剥头皮_20261007\_*.py`（研究聚合 / 出场优化 / MFE 统计 / 可复现性自检）
