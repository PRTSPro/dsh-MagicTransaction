# -*- coding: utf-8 -*-
# ═══════════════════════════════════════════════════════════════════════════════
# 🔴 **2026-11-12 拆分说明：本文件 = R5F，与 R5E 是两个身份，别再混用同一个文件名**
#    · 来历：本文件 = 2026-11-11 的「R5E 止损改造版」（`stop_px` 改造，`REQ-20261109-28`），
#      从 R5E **拆出另立名**。原因是 R5E 那个文件名必须与**线上指针绑定的 e0615999 版逐字节一致**
#      （`active_strategy.json` 里 `waiver.binding.match=true` 靠的就是这份 sha），
#      改造版不能挤在同一个文件名下。老板 2026-11-12 拍板：「stop_px 版另起名（如 R5F），
#      R5E 还原成线上版」。
#    · 与 R5E 的差异**只有一处运行期字段**：`CONFIG["name"]`（`crypto_magic_r5e` → `crypto_magic_r5f`）。
#      **策略逻辑、参数、模块 docstring、`CONFIG.desc` 全部逐字未改** —— docstring / desc 里的
#      "R5E" 字样是拆出时的原文留证（逐字副本原则），**身份只看 `CONFIG["name"]`**。
#    · ⚠️ **注册 ≠ 已验证 ≠ 可上线**：未上线、未采纳。A/B 读数（同池同窗口同成本同漏斗，
#      窗口 `20250101-20261107`，出处 `工作区\R5E止损改造_20261111\交付报告_填值与AB.md`）：
#        本文件 R5F（有 `stop_px`）：总收益 **16.97×**（`total_return` 倍数，不是敞口）/ 夏普 **2.792**
#                                    / MDD **−21.82%** / 强平 **5** 笔 / 敞口峰值 **3.6488×**
#        R5E（线上，无止损）      ：总收益 **15.01×** / 夏普 **2.482** / MDD **−21.87%**
#                                    / 强平 **11** 笔 / 敞口峰值 **4.1165×**
#      ⇒ 两条 verdict **都「不合格」**，卡在同一条线 MDD（−21.8% vs 老板线 −20.41%）；单窗口、
#        无滚动/OOS ⇒ **按老板口径不得作为上线依据**。
#    · 对照正本：R5E = `apps\strategy\examples\crypto\crypto_magic_r5e.py`（线上版 `e0615999…`）。
# ═══════════════════════════════════════════════════════════════════════════════

r"""crypto_magic_r5e.py —— Magic R5 **E 版**（= R5D + E1 入场闸 + lb 5x + 拆止损）· 正式注册策略文件

# ═══════════════════════════════════════════════════════════════════════════════
# 🔴 一句话定位：本文件 = `crypto_magic_r5d.py` 的 **lb 腿派生变体**，lb 腿三件事变了：
#    ① **E1 入场闸**：触发那根 4h 跌幅 > 15% 就不接刀（`lb_entry_r1_min=-0.15`）
#    ② **lb 交易所杠杆 3x → 5x**（`lb_lev=5.0`）
#    ③ **lb 止损拆掉**：`lb_stop=0.99`（sentinel，实质无止损；**不是 0**，见 §⑤）
#    老板 2026-11-09 拍板：「先把这个版本注册成R5E。然后对这个版本进行进一步的分析研究。」
#    ⚠️ **注册 ≠ 已验证 ≠ 可上线**：收益更高，但风险调整后三项全差（夏普 / MDD / 强平笔数，见 §③）。
#    身份是"被登记下来的研究资产"，不是"被采纳的上线策略"。
# ═══════════════════════════════════════════════════════════════════════════════

## ① 派生自（唯一正本，别自己重造）

| 角色 | 文件 | sha256（2026-11-09 快照，全 64 位） | 关系 |
|:--|:--|:--|:--|
| **母文件（本轮注册的直接来源）** | `工作区\MagicR5D_无止损5x_20261109\L5_same.py` | `1d9bb0a46a4232fa07fa57699866c22de4ab3163c05636cb67470a7893382338` | 本文件 = 它的**逐字副本**，只改 docstring / `CONFIG.name` / `CONFIG.desc` **三处**（+ 2026-11-09 加的 **4 行注释**，只解释 desc 读数为何不更新，见下方 ⚠️） |
| 上一环（E1 载体） | `工作区\MagicR5D_lb入场过滤_20261109\E1_r1.py` | `784b5bef6981355ee83adea7ca9256222167cad811571584f1416999c09edfad` | `L5_same` = 它 + **2 行**（`lb_lev` 3→5 / `lb_stop` 0.20→0.99） |
| 再上一环（B20 母本） | `工作区\MagicR5D_lb入场过滤_20261109\B20_base.py` | `d4570a66aa7a181661e318ed76c45c2e6f0defb0469b6ed6e9f705023e225d04` | `E1_r1` = 它 + **E1 入场闸**（增 9 行 / 删 2 行） |
| **注册锚点（唯一在册基线）** | `apps\strategy\examples\crypto\crypto_magic_r5d.py` | `30dfc644b134ad737a69241a28118f59c344d6946976a9797f7e6233305bc5aa` | `B20_base` = 它 + **lb 出场结构改造**（增 149 行 / 删 42 行） |

**血统链逐层差异行数（实测，非估算）**：`R5D → B20_base` 增 149 / 删 42 · `B20_base → E1_r1` 增 9 / 删 2 ·
`E1_r1 → L5_same` 增 2 / 删 2 · `L5_same → R5E` **只有 docstring + 2 行（name/desc）**。
复算命令 = `工作区\MagicR5_r5e注册_20261109\_血统差异.py`（只读，逐层打印差异行）。

**差异清单正本（两份，都随本文件交付）**：
* `工作区\MagicR5_r5e注册_20261109\差异_L5same_vs_r5e.diff` = **本文件 vs 母文件** ⇒ 只允许三处差异；
  出现别的行 = 注册被污染，按 §⑦「回滚」处理。
* `工作区\MagicR5_r5e注册_20261109\差异_r5d_vs_L5same.diff` = **本文件 vs R5D 在册版** ⇒ 相对 R5D 的全部实质改动，逐块可读。

> ⚠️ **2026-11-09 读数更新改动了本文件的 sha256**（`e0615999d5b9af6e…` → 新值见 §⑧）：
> 改动 = **模块文档字符串**（§③ 读数时效块 + 若干读数标注）**+ 4 行注释**（`CONFIG["desc"]` 上方，
> 解释那句旧读数为何不更新）；
> **可执行代码与 `CONFIG` 取值逐键未变** —— 证据 = 剥掉 docstring 后的 **AST 指纹前后逐位相同**
> （`3888bf8bb7f7674afcf0a67f1e7cf8c64a0b3f4bec2556dbf5cdfa81f593343f`；
> 复核脚本 `工作区\MagicR5E文件头更新_20261109\_verify_identical.py` 前后两文件各跑一次）。
> ⇒ 因此**注册快照** `差异_L5same_vs_r5e.diff`（"只允许三处差异"）**不再逐字成立**；
> 更新后的差异 = `工作区\MagicR5E文件头更新_20261109\差异_L5same_vs_r5e_更新后.diff`
> （逐行分类实测：差异 = 模块 docstring 块 + **4 行注释** + `name`/`desc` 那几行（与注册时同一批）；
> 明细见 `工作区\MagicR5E文件头更新_20261109\判据1b_血统差异分类.txt`。）

## ② 相对 R5D 的改动清单（逐条；表外没有别的实质改动）

分组：**[本轮]** = 本次注册的 lb 三件事；**[母本] = 上几轮已烘焙进 L5 血统、本轮原样继承**（**不是**本轮新做的）。

| # | 层 | 改什么（人话） | 旋钮（内部名） | R5D | **R5E** | 证据位置 |
|:--|:--|:--|:--|:--:|:--:|:--|
| 1 | **[本轮]** | lb 交易所杠杆 3x → **5x**（只管保证金：保证金不变、名义额 ×5/3） | `lb_lev` | `3.0` | **`5.0`** | `CONFIG.params.lb_lev` |
| 2 | **[本轮]** | lb **拆止损**（sentinel，实质无止损；语义见 §⑤） | `lb_stop` | `0.20` | **`0.99`** | `CONFIG.params.lb_stop` |
| 3 | [母本] | **E1 入场闸**：触发那根 4h 涨跌幅 `close/lag(close,1)-1 > -15%` 才接刀（`lag` 为 NULL 视为不接） | `lb_entry_r1_min` | 无此旋钮 | `-0.15` | lb 腿 SQL 的 `trig` 表达式 |
| 4 | [母本] | 止损基准**锚定"本游程首次触发"**的下一根开盘，持仓期内不再随新触发下移（R5D 会一直下移 ⇒ 20% 止损几乎不生效） | `lb_stop_anchor_first` | 无此旋钮（= `False` 行为） | `True` | lb 腿 SQL `bnd`/`g` 段 |
| 5 | [母本] | 止损判定改 **15m 收盘栅格**（R5D 只在每根 4h 收盘判一次 ⇒ 急跌一根 4h 直接跳过止损线） | `lb_stop_15m` | 无此旋钮（= 4h） | `True` | lb 腿 SQL `b15`/`s15` 段 |
| 6 | [母本] | 最长持有上限（根 4h） | `lb_hold_bars` | 无此旋钮（= 0 = 不设上限） | `0` | lb 腿 SQL `scan_rn` 上界 |
| 7 | [母本] | 回中轨只在浮盈时才算出货 | `lb_exit_profit_only` | 无此旋钮（= `False`） | `False` | lb 腿 SQL 出场判定 |
| 8 | [母本] | 回中轨参照 ma20 是否锚定入场那根 | `lb_exit_ma_anchor` | 无此旋钮（= `False`） | `False` | lb 腿 SQL 出场判定 |

**除上表 8 项外**：lb 腿的**信号 SQL 块被整体重写**（含 #3~#5 的实现，属 `B20_base` 那一层）；
**sh / panic / ub 三条腿的参数与 SQL、窗口、成本、池、调度层逐字未动**（证据 = 两份 diff：所有实质改动行都落在 lb 相关行，
且 `CONFIG.name` 之外没有任何非 lb 键变化）。**登记即原样资产化，本轮一个参数都没动。**

## ③ 🔴 风险声明（注册的硬门槛，交付读数时必须整段带上）

> 老板 2026-11-09 已看过这些数并决定注册。以下数字**都有出处**（全周期/2026 单年/滚动 10 窗三份分析报告），
> 不是估计值；口径 = 本金 10 万、`next_open`、`--crypto-anchor prev --converge 4`、资金费 live、逐仓、
> taker 5bp / maker 2bp / 滑点 5bp。
>
> 🕒 **读数时效 = 2026-11-09 mmr 修复后（本节为现行口径）**：当日引擎修了「**开仓即强平**」缺陷
> （开仓不校验「初始保证金 ≥ 维持保证金」，mmr ≥ 1/杠杆 的仓位一成交就当场强平；提交 `ca161b3`，
> 收尾报告 `工作区\mmr校验收尾_R5E重跑_20261109\交付报告.md`），并用**修复后引擎重跑本文件同一窗口**：
> **强平 16 → 12 笔**（少的 4 笔全是假强平：PYTHUSDT 2026-02-05 / 05-19 / 10-30 + TIAUSDT 2026-10-30），
> **MDD `0.19132897` 逐位未变**。⇒ 本节所有 `R5E` 列读数 = **修复后**值。
>
> | 口径 | run（唯一读数真源） | 关键指纹 |
> |:--|:--|:--|
> | **修复后（现行）** | `E:\A-data\工作区\MagicR5E扩池70_20261109\回测\crypto_magic_r5e\20261109_185425_20240201-20261108_full` | `engine_sha256 bfc0fcea…`／`strategy_sha256 e0615999…`（= 本文件注释更新前的 sha，见 §⑧）／池 n=58 = 本文件默认池 |
> | 修复前（对照 + 旧读数出处） | `E:\A-data\报告\回测\crypto_magic_r5e\20261109_152528_20240201-20261108_full` | `strategy_prefix.exe`（mmr 校验被关掉的对照二进制）／**无** `crypto.margin_short` 字段 |
>
> 🔴 **旧读数已作废**：`+6293.09% / 6,393,095 / 夏普 2.5994 / 强平 16 笔 / lb 9 笔 −921,527 / lb 盈亏比 0.6282`
> 是**修复前**口径（含 4 笔「开仓即强平」），**不许当现状引用**；根因 = 缺陷单 `DEF-20261109-03`（mmr 校验缺失，已修）。
> **未受修复影响、因此不必重跑的读数（有证据）**：主窗 / 2026 单年 / 滚动 10 窗 / R5D 全周期 —— 这些 run 逐笔复算
> 「mmr ≥ 1/杠杆」的开仓成交 **= 0 笔**（扫 108 个 run，只有 2 个修复前全周期 run 各命中 4 笔）
> ⇒ 修复对它们零影响。复算脚本 = `工作区\MagicR5E文件头更新_20261109\_breach_all_runs.py`。
>
> | 全周期指标 | 修复前（含 4 笔假强平） | **修复后（现行）** |
> |:--|--:|--:|
> | 总收益 | +6293.09% | **+6482.11%** |
> | 期末权益（元） | 6,393,095 | **6,582,106** |
> | 夏普（window_perf） | 2.5994 | **2.6155** |
> | MDD | −19.13% | **−19.13%**（`0.19132897` 逐位未变） |
> | 强平笔数（全腿） | 16 笔 | **12 笔** |
> | 强平亏损合计（trades `pnl` 合计） | −1,342,057 | **−1,290,540** |
> | 成交 / 拒单 | 2284 / 945 | **2276 / 949** |
> | 敞口倍数峰值 / 保证金占用峰值 | 3.8295 / 87.94% | **3.8295 / 87.94%**（逐位未变） |

1. **5x + 拆止损 ⇒ 强平线已经贴在止损线内侧，止损装回去也没用**：
   lb **强平跌幅中位 17.98%**（2026 单年实测；全周期 **17.20%**（修复后；修复前 17.14%）/ 主窗 18.20%）——
   **都低于原来的 −20% 价格止损线**。
   ⇒ 原设计前提「3x 时止损先于强平成立」在 5x 下**不成立**：价格还没跌到 −20%，仓位已经没了；
   **把 `lb_stop` 装回 0.20 也救不回来**（它比强平线更远）。
2. **全周期（2024-02-01 → 2026-11-08，1011 天）：收益更高，但三项风险指标都更差**
   （R5E 列 = 上条「修复后」口径；R5D 列出处的 run 逐笔复算 mmr 越界 0 笔 ⇒ 不受修复影响，见下注）：

   | 指标 | R5E（5x 无止损） | R5D（3x + 20% 止损） |
   |:--|--:|--:|
   | 总收益（%） | +6482.11% | +4550.63% |
   | 期末权益（元） | 6,582,106 | 4,650,632 |
   | 夏普（window_perf） | **2.6155（更差）** | 2.9138 |
   | MDD | **−19.13%（更差）** | −18.63% |
   | 强平笔数（全腿） | **12 笔（更差）** | 8 笔 |
   | lb 单腿强平（笔 / 元） | **5 笔 / −766,800** | 1 笔 / −41,117 |
   | lb 平均盈亏比 | **0.5793（更差）** | 1.0360 |
   | 敞口倍数峰值 Σ名义/净值 | 3.8295 | 2.2453 |
   | 保证金占用峰值 Σ保证金/净值 | 0.8794 | 0.7656 |

   * **R5E 列**（修复后）= run `20261109_185425_…`（见上方口径表）+ 腿级归因
     `工作区\MagicR5E文件头更新_20261109\_legattr_u58_postfix\腿级归因.json`
     （lb 回合 96 · 强平 **5 笔 / −766,800.38** · 平均盈亏比 **0.5793**；修复前同法 = 回合 100 · 9 笔 / −921,526.95 · 0.6282）。
   * **R5D 列** = run `E:\A-data\报告\回测\crypto_magic_r5d\20261109_124212_20240201-20261108_full`（引擎 `8f30452d…`，修复前）
     + 腿级归因 `工作区\MagicR5D_5x无止损_全周期_20261109\_runs\legattr_FULL_R5D`（lb 强平 1 笔 / −41,117.26 · 盈亏比 1.036）。
     该 run 逐笔复算 mmr 越界 **0 笔** ⇒ 修复对它零影响，**无需重跑**（未重跑，非"过期"）。
   * **修复让差距缩小、但没翻盘**：强平 16→12、强平亏损 −1,342,057→−1,290,540，
     **三项风险指标（夏普 / MDD / 强平）仍然全面更差**，MDD 逐位未变。

3. **2026-02-05 单日 −13.38%（同日 R5D −8.17% ⇒ 放大 1.64 倍），而且当天一笔强平都没有**：
   口径 = **2026 单年 run**（独立 10 万本金）`E:\A-data\报告\回测\crypto_magic_r5d\20261109_134211_20260101-20261108_full`
   —— 该 run 逐笔复算 mmr 越界 **0 笔** ⇒ 不受 2026-11-09 修复影响（同窗口 R5D = `20261109_134433_…`）。
   实测当日 **12 条成交**（按 `decision_time` 计）全是开/平仓、`action=liquidation` **0 条**
   （`equity_curve.csv` 109,330.07 → 94,697.05）。
   ⇒ 这 −13.38% 是**浮亏直接打穿权益**，不是爆仓；次日（2026-02-06）**+35.80%** 又弹回来。
   ⇒ **日内尾部没有任何拦截机制**：止损已拆（无价格出口）、`max_margin_ratio=1.00` 也不拦未实现浮亏、
   `max_gross_ratio` 未声明 ⇒ 同一天能亏 13%，同一天也能赚 36%。
   （补充：**全周期口径**下同一天只有 −5.35%，且修复后当天 **0 笔强平** —— 修复前那 1 笔 PYTHUSDT −7,822 正是假强平。）
4. **lb 盈亏比在 2026 单年反过来**：全周期 **0.5793 vs R5D 1.0360**（更差；修复前 0.6282），
   但 2026 单年 **0.5246 vs 0.3164**（更好；两个 2026 单年 run 均不受修复影响，见 §③.3 口径）。
   ⇒ lb 的劣势**来自 2024–2025，不来自 2026**；别把 2026 的读数当成"5x 让 lb 变强了"。
5. **滚动 10 窗（6 个月窗 / 每次前移 3 个月，每窗重置本金 10 万）：收益 10 胜 0 负，但夏普只有 2/10 窗更好**；
   中位窗 收益 +144.05% vs +103.92%、**中位夏普 3.244 vs 3.437**、中位 MDD −13.38% vs −12.62%。
   ⇒ 赢的是收益，输的是风险调整后质量。
   （这 10 个窗的 run 逐笔复算 mmr 越界 **0 笔** ⇒ 不受 2026-11-09 修复影响，未重跑；复算脚本见 §③ 口径表。）
6. **档位丢单（外部缺陷，未修）**：全周期 **142 笔**被交易所杠杆档位**整笔拒掉**（= `crypto.leverage_caps.rejects_n`；
   占**开仓决策 1495 条**的 **9.50%**。⚠️ 旧文那个 `10.90%` 是**另一个口径** = **复算超档 163 笔** ÷ 1495，
   出自 `工作区\MagicR5D_5x无止损_全周期_20261109\报告.md` 的表；两个数别混用，修复后引擎侧同为 142 笔）
   （主窗 25 笔） ⇒ **本文件的所有读数都被截断**。缺陷单 `DEF-20261109-02`（status=open，未修）
   已登记该引擎行为；**修复后本文件必须全周期 + 10 窗全部重跑**，现有读数不能作为最终结论。
   注意：R5D 也被拒 55 笔（3.72%）⇒ 这是**两组共有的口径缺陷**，不是 5x 独有，但 5x 被放大。
7. **一句话结论**：**本版本收益更高，但风险调整后更差；注册 ≠ 已验证 ≠ 可上线。**
   它没有让策略变强，只是让它更激进 —— 差额主要来自「复利路径 + lb 名义额放大 1.67 倍」，
   而不是 alpha 变强（sh / panic / ub 三腿代码一字未改，却因权益路径抬高而分别 +61% / +72% / +23%）。
   （mmr 修复只摘掉 4 笔假强平：收益 +6293.09%→+6482.11%、强平 16→12，**MDD 逐位未变**、
   三项风险指标仍全面更差 ⇒ **本条结论不变**。）

## ④ 已知边界（交付读数时必须一起说）

1. **池存活偏差**：58 只裸代码、`pit=false`，未做 PIT 成分 ⇒ 存活偏差方向未知。
2. **资金费未按腿拆**：legattr 已按腿归集，但与引擎 `funding_paid` 的差仍在 identity 残差里。
3. **显著性不足**：滚动窗 3 个月步长 / 6 个月窗 ⇒ 相邻窗共享一半数据，**有效独立窗仅 5~6 个**，
   10 个窗的胜负计数**不能当二项检验用**。
4. **成本敏感性未测**：只跑缺省成本；5x 的高换手是否被成本吃掉，要换 taker/maker/slippage 各一档才知道。
5. **早期窗（2024-02 ~ 2024-07）缺 sh 腿**：`bars_start=20230920` + `sh_min_rn=2400 根 4h ≈ 400 天`预热
   ⇒ sh 腿的 rn 门槛约 **2024-10** 才打开，早窗里 sh 贡献为 0 ⇒ **早窗不是完整四腿**（滚动表如实保留，未换起点）。
6. **档位拒单截断读数**（见 §③.6）：两组都被拒，本文件被拒更多。

## ⑤ 机制（与 R5D 相同；要改先读 R5D 文件头与 `报告\回测\crypto_magic_r5\NOTES.md`）

* **信号栅格 = 4h**：`crypto:15m` bar 精确重采样成 4h（`b4`，OHLCV 逐位相同），信号时间戳对齐到 4h 桶末；
  `bars="crypto:15m"` 只是**执行/盯市栅格**（强平在 15m 极值上判）。
* **四条腿**（信号层各出一份 SQL，已逐字内联）：sh 下跌后反弹做空 / lb 布林下轨回归做多 /
  panic 恐慌反转做多 / ub 布林上轨回归做多。**腿内不输出任何仓位列**，定仓**只有调度层一处**。
* **调度层**（`u` / `best` / `out_rows`）：跨腿 `prio` 升序优先，每 bar 每标的最多一个目标；
  开仓一律 `frac` + `leverage`（保证金 = 权益×frac，名义 = 保证金×杠杆）；没有腿想法时写
  `weight=0.000001` 当平仓标记。**平仓只能走 `weight` 目标语义**（`frac` 没有平仓语义）。
* **manage() 通路**（载体 v7 起专有，本文件原样继承）：从**参考态成交**（`ctx.trades()`）恢复 panic 事件表 ⇒
  在第 12 根 15m 决策戳发 `ctx.close(sym, leg="panic")`。⚠️ 因此**必须两遍收敛 + `--crypto-anchor prev`**：
  第 1 轮 prev 锚点是幻想试跑、参考态没有 panic 成交 ⇒ 本轮推迟不动手（不是错误）；第 2 轮起才有真实成交可排期。
  **不带 `--crypto-anchor prev` 就跑，等于这条规则静默不生效。**

### 四条腿的仓位（`frac` 与 R5D 逐字相同；**只有 lb 的杠杆变了**）

| 腿 | 人话 | 保证金占权益 `frac` | 交易所杠杆 | 每笔名义占权益 |
|:--|:--|--:|:--:|--:|
| sh | 下跌后反弹做空 | 6.18485% | 3x | 18.5546% |
| **lb** | 布林下轨回归做多（**本版三处改动的对象**） | 6.18485% | **5x** | **30.9243%** |
| panic | 恐慌反转做多 | 5.00000% | 3x | 15.0000% |
| ub | 布林上轨回归做多 | 3.33333% | 3x | 10.0000% |

同腿可多仓 ⇒ 实际占用会叠加，以产物 `crypto.book.margin_peak` 为准（本版峰值 87.94% 全周期 / 92.52% 主窗）。

### 🔴「拆止损」的真实含义（`lb_stop=0.99` 是 sentinel，**不是 0**）

lb 腿的止损在 SQL 里是**三处**同一个谓词（`L5_same` 第 716 / 729 / 742 行，
`close <= next_open * (1.0 - __LB_STOP__)`：4h 栅格一处、15m 档两处），**三处都直接代入 `lb_stop`、
没有任何 `lb_stop > 0` 的保护**。因此：

* `lb_stop = 0.99` ⇒ 阈值 = 入场价 × 1% ⇒ 需要 **−99%** 的价格跌幅才触发 ⇒ **实质等于没有止损**
  （这就是"拆止损"的机械含义：不是删代码，是把阈值推到不可达）；
* `lb_stop = 0`（**危险，别这么写**）⇒ 阈值 = 入场价 × 100% ⇒ **任何收盘价 ≤ 入场价就触发**
  ⇒ 会变成"跌破入场价就走"，与"拆止损"**正好相反**。
* 结论：**"无止损"只能用 0.99 这种 sentinel 表达**；将来若要在 5x 下把止损装回去，
  它必须**紧于 17% 左右的强平跌幅**才有意义（原 20% 止损比强平线更远，装了也是装饰）。

## ⑥ 自包含与账户级闸

* **自包含**（老板 2026-11-02 硬约束）：运行期零依赖 —— 不 `import`、不读文件、不用 `__file__`。
  四条腿的 SQL 已逐字内联；`np`（numpy）由 loader 的受限命名空间注入。部署只传这一个 `.py`
  （`远端实盘.py deploy-strategy`）。判据 = 门禁「策略契约」域 ④。
* **账户级闸**：`max_margin_ratio = 1.00`（Σ保证金/权益）—— **声明**，作制度兜底。
  🔴 本版**保证金占用峰值 87.94%（全周期）/ 92.52%（主窗）**，**已经贴着 1.00 这道闸**：
  再多开 1~2 个同腿仓位就会被它拦单（与 R5D 的 76.56% 相比，安全垫基本用光）。
  **别以为它提供了账户级保护**：它只拦"新开仓把 Σ保证金推过 100%"，**不拦未实现浮亏**（见 §③.3）。
  `max_gross_ratio`（Σ名义/权益）**不声明**（老板 2026-11-02 令：敞口闸 10.0 + 不拦单）；
  本版敞口倍数峰值 3.8295（全周期）/ 4.1166（主窗）。
  ✅ 这两个峰值（87.94% / 92.52% / 3.8295 / 4.1166）在 **2026-11-09 mmr 修复前后逐位未变** ——
  实测：修复前 `20261109_152528` 与修复后 `20261109_185425` 的 `crypto.book` 同为
  `gross_peak 3.829468` / `margin_peak 0.87945`（主窗 4.116558 / 0.925195 亦同）。

## ⑦ 运行 / 读数 / 回滚

    :: 主窗（2025-01-01 → 2026-11-07；等价于母文件那次 L5_same 的窗口，用于**注册复现对拍**）
    set PYTHONIOENCODING=utf-8
    set ADATA_STRATEGY_MEM_LIMIT=6GB
    set ADATA_STATE_MAX_ROWS=8000000
    %PY% scripts\v2\adata.py app strategy backtest ^
        --strategy apps\strategy\examples\crypto\crypto_magic_r5e.py ^
        --start 20250101 --end 20261107 --fill-mode next_open --capital 100000 ^
        --crypto-anchor prev --converge 4 ^
        --json-out 工作区\MagicR5_r5e注册_20261109\_envelope_主窗.json

    :: 全周期（2024-02-01 → 2026-11-08；数据水位 2026-11-08 23:45 = 完整日，§③ 的数字来自这个窗口）
    %PY% scripts\v2\adata.py app strategy backtest ^
        --strategy apps\strategy\examples\crypto\crypto_magic_r5e.py ^
        --start 20240201 --end 20261108 --fill-mode next_open --capital 100000 ^
        --crypto-anchor prev --converge 4 ^
        --json-out 工作区\MagicR5_r5e注册_20261109\_envelope_全周期.json

    :: 读数（交付口径）
    cd /d E:\A-data\apps && %PY% -m strategy verdict --run <上条 data.artifact_dir> --md <任务目录>\交付读数.md

> 🔴 `ADATA_STATE_MAX_ROWS=8000000` **不是可选项**：本策略有 manage 两遍通路，全窗状态表行数远超缺省上限
> **2,000,000** ⇒ 不带就 `bad_args` **rc=2**（2026-11-08 R5D 注册时实测踩到，R5E 同构）。
> 它放宽的是**状态表规模保护**（防爆量），**不是**正确性判据；历史 E 侧实验 run 也用同一值（可比）。

**回滚方式（删文件即回到 R5D）**：本文件与 `crypto_magic_r5d.py` 是**并列的两个文件**，
R5D 一个字都没改 ⇒ 删掉本文件、把回测/部署指回 `crypto_magic_r5d.py` 即完全回滚（无状态要清）：

    del apps\strategy\examples\crypto\crypto_magic_r5e.py

## ⑧ 读数与留痕（本文件不抄读数，避免两处真源漂移）

* **正式产物（唯一读数真源）** = `报告\回测\crypto_magic_r5e\<run_id>\`（由 `CONFIG.name` 决定命名空间）；
  `run.json` 的 `strategy_sha256` 与本文件**逐字节对应** ⇒ 谁都能核"这份读数是不是这个文件跑出来的"。
  ⚠️ **2026-11-09 的唯一例外（本单造成的）**：当日做过一次**只改注释/docstring** 的读数更新，
  本文件全文 sha256 由 `e0615999d5b9af6ed5b5d4e4475af29f84e8bcaa8229de81ac8f2cb9bba32b54`
  变为**新值** —— ⚠️ 文件里**不能写自己的新 sha**（一写就再变），实测值见交付报告
  `工作区\MagicR5E文件头更新_20261109\交付报告.md`。
  ⇒ 现行基线 run `20261109_185425_…` 记的是**更新前**的 `e0615999…`（同一份可执行代码，只是 docstring 不同）。
  **核对办法**：算**代码指纹**而不是全文 sha —— 剥掉 docstring 后的 AST 指纹
  `3888bf8bb7f7674afcf0a67f1e7cf8c64a0b3f4bec2556dbf5cdfa81f593343f` 在更新前后逐位相同；
  再跑一次会得到新的 `strategy_sha256`，**读数应逐位相同**（本单未重跑 ⇒ 列为“未验证”，见交付报告）。
* 读数解读 / 逐行差异 / 门禁逐域 rc / **哪些没验证怎么验证** = `工作区\MagicR5_r5e注册_20261109\文件说明.md`
  + 同目录 `交付读数.md`（`strategy verdict` 输出）+ 两份 `.diff`。
  2026-11-09 的读数更新见 `工作区\MagicR5E文件头更新_20261109\交付报告.md`（含 before/after 片段、sha、门禁 rc）。
* 🔴 交付纪律：**§③ 风险声明与 §④ 已知边界必须随读数一起出现**，不许只贴收益；
  **"注册了"不等于"验证过"，更不等于"可上线"**。
"""

CONFIG = {
    "name": "crypto_magic_r5f",
    "market": "crypto",
    # 🔴 注册版（老板 2026-11-08）：= R5C 只改两处（延迟 2 根入场 + 第 12 根仍亏全平）。
    #    **注册 ≠ 已验证**：滚动 10 窗口 6:4 未达 2/3、统计不显著（风险声明见文件头 §③）。
    # 🔴 **下面这个 `desc` 里的读数是「注册当时（2026-11-09 修复前引擎）」的快照，故意不更新**：
    #    本单边界 = 不动任何 CONFIG 取值 ⇒ desc 字面值逐字保留（`CONFIG` 逐键与注册时相同）。
    #    现状读数以文件头 §③ 的「修复后」口径为准（总收益 +6482.11%、夏普 2.6155、**强平 12 笔**、MDD 逐位未变）。
    #    ⇒ desc 里那句"强平 16 笔"是**历史值，不是现状**；别拿它当交付读数。
    "desc": "MagicR5e = R5D + E1 入场闸 + lb 5x + 拆止损；"
            "🔴 风险未消除：全周期夏普 2.5994<2.9138、MDD −19.13%、强平 16 笔 vs 8 笔；"
            "注册≠已验证≠可上线，详见文件头 §③",
    "bars": "crypto:15m",
    "freq": "15min",
    "period": ["20240201", "20261030"],
    "funding": "live",
    # 🔴 行为敏感校准常量（不是上市日期）：装载起点的绝对锚，决定 rn 门槛何时打开。语义与取值都不许动。
    #    **必须在 CONFIG 顶层**（2026-11-08）：门禁「策略层测试」的 `test_magic_bars_start.py` 是
    #    r5 2026-11-04 漏项（子窗里 sh 腿整段失效）的根因回归，它只读顶层键；params-only 会判红。
    #    ⚠️ 2026-11-07 曾挪进 `params` 想让 `--params` 覆盖 —— 那是**错的落点**（判据看不见 ⇒ 假绿/假红）。
    #    对实际装载窗口两者等价（`sources.materialize_bars_crypto` 读 `_cfg.get(…) or _prm.get(…)`）；
    #    代价：顶层优先 ⇒ `--params '{"bars_start":…}'` 不再生效（该键已从 params 删除，再用即 bad_args）。
    "bars_start": "20230920",
    "crypto_columns": ["funding_3d"],
    "universe": ["crypto:1000BONKUSDT,1000LUNCUSDT,1000PEPEUSDT,1000SHIBUSDT,AAVEUSDT,ADAUSDT,APEUSDT,APTUSDT,ARBUSDT,ARKUSDT,ATOMUSDT,AVAXUSDT,AXSUSDT,BCHUSDT,BIGTIMEUSDT,BLURUSDT,BNBUSDT,BTCUSDT,CFXUSDT,DOGEUSDT,DOTUSDT,DYDXUSDT,EGLDUSDT,ETCUSDT,ETHUSDT,FETUSDT,FILUSDT,GALAUSDT,GASUSDT,GMTUSDT,ICPUSDT,IMXUSDT,INJUSDT,IOTAUSDT,LDOUSDT,LINKUSDT,LTCUSDT,LUNA2USDT,MASKUSDT,MEMEUSDT,MINAUSDT,NEARUSDT,OPUSDT,ORDIUSDT,PYTHUSDT,RUNEUSDT,SANDUSDT,SEIUSDT,SOLUSDT,STXUSDT,SUIUSDT,SUSHIUSDT,TIAUSDT,TRBUSDT,UNIUSDT,WLDUSDT,XRPUSDT,YFIUSDT"],
    "params": {
        # ══════════════ 引擎 / 装配层（非 SQL，引擎读）══════════════
        # ⚠️ `bars_start` **不在这里**：已挪到 `CONFIG` 顶层（2026-11-08，见顶层那行注释）。
        #    两处真源 = 漂移；门禁判据也只认顶层。`--params '{"bars_start":…}'` 因此不可用
        #    （未声明 ⇒ bad_args，fail-closed，不会静默失效）。
        # 🔴 语义仍是"决定 sh 腿 rn 门槛何时打开的绝对锚"；实测：加长前伸会改变 lb/ub 滚动窗口初值
        #    ⇒ 400 天前伸把全窗 MDD 从 −19.57% 打到 −31.14%，**不要**为了"更严谨"加长。
        # 前伸：取各腿最大 SQL 窗口（sh 的 MA300）与 400 的较大者 ⇒ 杜绝"窗口函数短窗估计"
        "bars_warmup_bars": 12800,
        "trade_start": "2024-02-01",       # 🔴 唯一真源：SQL 里的 TIMESTAMP 由它渲染
        "max_positions": 10,
        # 引擎全局杠杆缺省（每笔决策自带 leverage 列 ⇒ 该键只是兜底；版本B 四腿都是 3x）
        "leverage": 3.0,
        "rebalance_tol": 0.005,
        "weight_rebalance": True,
        # ── 账户级闸（引擎已支持，声明即生效）：None = 不拦；数值 = 上限 ──
        # max_gross_ratio（Σ名义/权益）**不声明** = 老板 2026-11-02 令「敞口闸 10.0 + 不拦单」
        "max_margin_ratio": 1.00,   # Σ保证金/权益 上限：制度兜底，版本B 峰值 76.56% ⇒ 不触发

        # ══════════════ 四腿独立开关（2026-11-07；缺省全开 = 零行为变更）══════════════
        # 关掉 = 该腿**整段不进候选集 `u`**（在 `u` 的 UNION ALL 分支上过滤），不是 signal=0/frac=0。
        # ⚠️ 不许用"保留行 + 权重 0"实现：`u` 的 (标的,bar) 全集正是平仓标记 `weight=0.000001` 的
        #    `NOT EXISTS` 输入 ⇒ 留在 `u` 里会把**其他腿的持仓**平掉（NOTES §13.6②/§14.4 同一机制）。
        # 四腿全关 ⇒ `signals()` 抛 ValueError（fail-closed，CLI rc=2），不会被当成空策略静默跑。
        "leg_sh_on": True,           # sh   下跌后反弹做空
        "leg_lb_on": True,           # lb   布林下轨回归做多
        "leg_pn_on": True,           # panic 恐慌反转做多
        "leg_ub_on": True,           # ub   布林上轨回归做多

        # ══════════════ 调度层仓位（版本B 定稿值）══════════════
        # ── sh/lb 风险归一后的保证金 frac（frac = (20.41% ÷ 5.5) ÷ (20% × 3) = 0.0618485）──
        "sh_frac": 0.0618485,
        "lb_frac": 0.0618485,
        # panic/ub 的 frac = 原值 ÷3（1x→3x，名义不变：0.15→0.05 / 0.10→0.0333333333）
        "pn_frac": 0.05,
        "ub_frac": 0.0333333333,
        # 调度层杠杆（版本B：四腿全部 3x。L* = 4.55x 是硬上限 ⇒ 3x 是「止损先于强平」成立的档）
        "sh_lev": 3.0,
        "lb_lev": 5.0,
        "pn_lev": 3.0,
        "ub_lev": 3.0,
        # 各腿 adverse 价格止损幅度（四腿同一口径 20%）
        "lb_stop": 0.99,  # 拆止损 sentinel: SQL 无 lb_stop>0 保护, 0.99 = 实质无止损 (见 报告.md)
        # 🔴 2026-11-11：价位列生效必须配 `--bar-path != off`（否则引擎 fail-closed 拒跑）
        #    `h_first` = 一根 bar 内按 O→H→L→C 走；单价位时与 l_first 等价（见 B5 判据）。
        "bar_path": "h_first",
        "pn_stop": 0.20,
        "ub_stop": 0.20,

        # ══════════════ 调度层旋钮（昨天 15 轮实验用到的开关；缺省 = 关/等价现状）══════════════
        # 栅格：4h 桶（b4 重采样）。⚠️ 改它 = 改信号时间轴；按「K 线根数」换算窗口，别按日历时间换。
        "grid_hours": 4,
        # 腿信号相位 = 桶起点 → 桶末的偏移秒数（4h 桶末 = 4×3600 − 900（15m 执行栅格））
        # ⚠️ 昨天实测：任何相位错开都会在 2025-10-10 把 panic 腿打成归零（NOTES §13.2 #5/#6）⇒ 缺省全 0 偏移
        "sh_phase": 13500,
        "lb_phase": 13500,
        "pn_phase": 13500,
        "ub_phase": 13500,
        # 全局敞口标定系数（乘在每笔开仓保证金上；1.0 = 关闭）。研发期用 0.952727 把变体标定到基准同敞口。
        "sched_expo_cal": 1.0,
        # sh 流动性分档（S1SH 候选）：qv20 ≥ 门槛的标的**保证金 frac × 倍数**（不是杠杆！）。
        # 🔴 为什么不能乘杠杆：`leverage` 必须是正整数（交易所约束），×1.5 ⇒ 4.5x ⇒ 引擎 `bad_args`
        #    （2026-11-07 实测踩到：108,499 行 leverage=4.5 被拒）。分档是"给大票多投保证金"，本来就该乘 frac。
        # 🔴 缺省 1.0 = 关（现状）。原腿设计值 2.0、R5 候选值 1.5；两者都**不是**现状，开它 = 改行为。
        "sh_liq_mult": 1.0,
        "sh_liq_qv_th": 200000000.0,

        # ══════════════ 腿「sh」旋钮（下跌后反弹做空）══════════════
        "sh_ma_win": 300,            # 均线窗口（根 4h）；`MA300` = 50 天
        "sh_mom_bars": 30,           # `ret5` 的 lag 根数（30 根 4h = 5 天）
        "sh_qv_win": 120,            # 成交额均值窗口（根 4h）
        "sh_qv_bars_per_day": 6.0,   # 4h 根 → 日的换算（6 根/天）
        "sh_rally_th": 0.15,         # 触发：5 天涨幅 ≥ 15%
        "sh_qv_min": 100000000.0,    # 触发：20 日均成交额门槛（流动性）
        "sh_min_rn": 2400,           # 触发：bar 年龄门槛（根；⚠️ 与 bars_start 配套，改它须重校准）
        "sh_hold_bars": 40,          # 最长持有根数（4h）
        "sh_target": 0.09,           # 空头 9% 价格目标（close ≤ entry×(1−9%)）
        "sh_stop": 0.20,             # 空头 adverse 止损（close ≥ entry×(1+20%)）
        "sh_signal_from": "2022-02-01",  # 信号生效下界（结构常量：早于 bars_start ⇒ 恒真，勿调）

        # ══════════════ 腿「lb」旋钮（布林下轨回归做多）══════════════
        "lb_win": 20,                # 布林窗口（根 4h）
        "lb_sd_mult": 2.0,           # 下轨 = ma − k×sd
        "lb_ratio_min": 1.05,        # 触发：ratio = (ma − k·sd)/close ≥ 1.05（即收盘低于下轨 5%）
        "lb_funding_max": 0.0008,    # 拥挤度闸（r4b leg_params 覆盖值；**逐字保留**，见 NOTES §12）
        # ══ ★本轮（REQ-20261109-08）入场闸旋钮（缺省值 = 该变体的取用值；语义见报告）══
        "lb_entry_r1_min":             -0.15,   # 入场闸 E1（人话：触发那根 4h 跌幅超过 15% 就不接刀）
        # ── ★出场结构实验（2026-11-08 REQ-20261108-24；缺省值 = 与改造前逐位等价）──
        # lb_hold_bars（人话：最长持有上限，单位 = 根 4h 合约 K 线）：0 = 不设上限（= 改造前行为）；
        #   N>0 = 自「本游程首次触发」起最多持有 N 根 4h（= 4N 小时），超时按该根收盘平仓、下一根 15m 开盘成交。
        "lb_hold_bars": 0,
        # lb_stop_anchor_first（人话：止损基准锚定「首次触发」）：False = 改造前行为 —— 持仓期内
        #   每来一次新触发就把 entry 基准下移到最新触发价（⇒ −20% 止损线跟着下移，实测几乎不生效）；
        #   True = 锚定「本游程首次触发」的下一根开盘价，持仓期内不再重置。
        "lb_stop_anchor_first": True,
        # ---- 第二轮出场结构（2026-11-09 REQ-20261109-05）：止损档位 / 栅格 / 出场目标改造 ----
        # lb_stop_15m（人话：止损改按 15 分钟收盘判定）：False = 现状（每根 4h 收盘判一次，
        #   急跌一根 4h 会直接跳过止损线）；True = 持仓期内逐 15m 收盘判，触发那根 15m 结束后
        #   下一根 15m 开盘成交，成交价离止损线更近。基准价仍是「首次触发的下一根开盘」。
        "lb_stop_15m": True,
        # lb_exit_profit_only（人话：回中轨只在浮盈时才算出货）：False = 现状（收盘价 >= 滚动 ma20 就走，
        #   下跌趋势里 ma20 跟着下移，可能亏 24% 才"回到中轨"）；True = 只认收盘价高于入场价的那次回中轨，
        #   浮亏的回中轨不算，继续持有到止损。400 根 4h（1600 小时）仍无盈利回中轨 ⇒ 按当根出场（安全阀）。
        "lb_exit_profit_only": False,
        # lb_exit_ma_anchor（人话：回中轨的参照 ma20 用「入场那根」的，不用滚动的）：
        #   False = 现状；True = 只有当收盘价爬回入场时的中轨（入场后不再下移）才算回中轨。
        "lb_exit_ma_anchor": False,

        # ══════════════ 腿「panic」旋钮（恐慌反转做多）══════════════
        "pn_sig_win": 60,            # σ 估计窗口（根 4h）
        "pn_vol_win": 30,            # 量比窗口（根 4h）
        "pn_r1_th": -0.08,           # 触发 A：单根跌幅 ≤ −8%（同时是 prio 的"严重"阈值）
        "pn_r3_th": -0.12,           # 触发 B：3 根跌幅 ≤ −12%
        "pn_severe_mult": 1.5,       # prio 权重：单根跌幅达 pn_r1_th 时 ×1.5
        # ★STACK3 基线（2026-11-07 REQ-20261107-16）：**只持有 1 根**
        #   ⚠️ 语义：`pn_hold_bars` 是"最长持有根数"，也是扩展档（pct/atr/low + 止盈）的**扫描深度**；
        #      1 ⇒ 持有上限 4 小时、扫描区间 1 根 4h（= 16 根 15m）。
        "pn_hold_bars": 1,
        "pn_rank_cap": 10,           # 同 bar 最多开仓名次（按 prio 降序）
        # ══════════════ panic 出口旋钮（2026-11-07 REQ-20261107-15 三条件叠加；缺省 = 零行为变更）══
        # 缺省组合（pn_stop_mode="pct" 且 pn_tp_pct=0 且 pn_tp_rr=0）⇒ 走原有 plan/scan15，SQL 与 pc 逐字相同。
        # 非缺省才整段替换成 `_PLAN_EXT_15M`（动态止损 / 止盈，**15m 收盘判定**）。
        "pn_stop_mode": "pct",       # ★r5c（AB）：**固定百分比止损**（= pn_stop 0.20）；"low"/"atr" 是保留的实验旋钮
        "pn_stop_atr_mult": 2.0,     # atr 档：ATR 倍数
        "pn_stop_atr_win": 14,       # atr 档：ATR 窗口（根 4h）
        "pn_stop_low_win": 20,       # low 档：最近 N 根 4h 最低价（含触发根 r0，与 pex 同口径）
        "pn_tp_pct": 0.0,            # 百分比止盈（0.0 = 无）；收盘 >= 入场×(1+pct) 即出场（15m 栅格）
        "pn_tp_rr": 0.0,             # R 倍数止盈（0.0 = 无）；与 pn_tp_pct **互斥**，同时 >0 ⇒ fail-closed
        # ★新旋钮 ①（2026-11-07 REQ-20261107-13）：panic **同时持仓数上限**。
        #   语义：某事件开仓时刻（t0）若本腿**已有 ≥N 个仓位在持**（其 t_exit > 本事件 t0）
        #         ⇒ 该事件**整笔丢弃**（不是缩小仓位、也不是延后入场）。
        #   `0` = 不限 = **现状**（缺省）。实现见 `cap_walk`（全局按 t0 贪心的递归状态机）。
        #   ⚠️ 含义是"在线贪心"：先到先得，后到且已满则丢，不回溯替换。
        "pn_max_conc": 0,
        # ★新旋钮 ②：panic **止损判定栅格**。`"4h"` = 现状（逐 4h 收盘判，扫描 3 根 4h）；
        #   `"15m"` = 逐 15m 收盘判，扫描 `pn_hold_bars × 16` 根 15m（3 根 4h = 48 根 15m，
        #   **最长持 12 小时的时间跨度不变**），成交仍在触发后的下一根 15m 开盘。
        "pn_stop_grid": "15m",       # ★STACK3：止损/止盈的**判定栅格 = 15m 收盘**（成交仍在下一根 15m 开盘）
        # ★旋钮 ③（沿用 REQ-20261107-12 方案 B）：panic **出场权自有** —— 持仓期内调度层不写
        #   兜底平仓标记（weight=1e-6 / prio=9.0）。缺省 False = 现状。
        "pn_exit_own": False,

        # ══════════════ 腿「ub」旋钮（布林上轨回归做多）══════════════
        "ub_boll_win": 20,           # 布林窗口（根 4h）
        "ub_ma_win": 50,             # 市场宽度用的均线窗口（根 4h）
        "ub_amt_win": 60,            # 成交额均值窗口（根 4h）
        "ub_boll_k": 2.0,            # 上轨 = ma + k×sd
        "ub_ratio_max": 0.95,        # 触发：(ma + k·sd)/close ≤ 0.95（即收盘高于上轨 5%）
        "ub_amt_mult": 3.0,          # 触发：本根成交额 ≥ 3× 均值（**活的**流动性闸）
        "ub_breadth_min": 0.20,      # 触发：市场宽度（收盘 > ma50 的标的占比）≥ 0.2（**活的**）
        "ub_hold_bars": 4,           # 最长持有根数（4h）
        # ══════════════ ★精确版 panic 梯度减仓（本载体专有；缺省开）══════════════
        # 老板 2026-11-08 原话口径：「第 5 根减 1/4、第 12 根仍亏全平、到期平仓」。
        # 与 11-08 近似版的区别 = 减仓**按腿**（decisions 带 leg ⇒ 引擎只平 panic 腿份额），
        # 不是打在标的净持仓上（那会把别的腿一起削）。
        # 时间戳口径 = DEF-20261108-02 §11：bar k 的 time 戳 = t_fill + 15k 分钟，
        # 决策戳 T 的成交价 = close(T) ⇒ bar5 收盘判写 +75min、bar12 写 +180min。
        "precise_on": True,          # 总开关（False ⇒ manage 立即返回，用于等价性对照）
        "pn_cut_bar5": 5,            # 第几根 bar 收盘做第一次减仓（bar0 = 成交那根）
        "pn_cut_bar12": 12,          # 第几根 bar 收盘做"仍亏全平"判定
        # 🔴 2026-11-08 消融：两条规则各自独立开关（**缺省关**，互不牵连）。
        #    cut5_on=True 才做 bar5 减仓；cut12_on=True 才做 bar12 仍亏全平。
        #    两者都关 + precise_on=True ⇒ manage 空转（等价基线，用于消融的 A 组）。
        # 🔴 R5D 烘焙（2026-11-08）：cut5_on=False（**另一条规则不动**：老板原话「其余规则与 R5C 相同」）
        #    + cut12_on=True（**改动②**）。
        "cut5_on": False,
        "cut12_on": True,
        # 🔴 2026-11-08 新实验（老板）：panic 腿**延迟 N 根 K 线入场**（N×15min 平移到决策时刻）。
        #    0 = 不延迟；🔴 R5D 烘焙 = **2**（**改动①**，老板 2026-11-08 注册）。
        #    ⚠️ 改成 0 即退回 R5C 的入场时点，但那时 cut12 的 bar 编号也整体前移 2 根（别混着改）。
        "pn_delay_bars": 2,
        "pn_cut_frac": 0.25,         # 第一次减掉该腿份额的比例（老板原话：1/4）
        # 🔴 2026-11-20 出场语义声明（老板令「策略声明 / 监控展示 / 策略行为」三处对齐；
        #    正本 = 缺陷单 DEF-20261103-19）。**只是声明，不改任何行为、不改进参数值。**
        #    · 本文件是**多腿合一**：每腿各自持有上限（sh_hold_bars=40 / lb_hold_bars=0 =
        #      不设上限 / pn_hold_bars=1 / ub_hold_bars=4）。
        #    · sh 腿是「span 并集」语义（连续触发时覆盖终点一路后推、signal 恒 -1）⇒
        #      **合并仓位既没有单一持仓上限、也没有单一平仓触发价**。
        #    · 监控只在 `exit_semantics == "span_union"` 时改写话术；这里刻意写 `per_leg`
        #      ⇒ 不把单腿的「单段上限」话术套到合并仓位上。
        #    · 这三个键**不是决策列**、引擎不读、不进 SQL ⇒ 不影响回测读数。
        #      （本文件与 R5E 的身份差异只认 `CONFIG["name"]`；本次未动 docstring，逐字副本身份不变。）
        "exit_semantics": "per_leg",
        "exit_semantics_ref": "DEF-20261103-19",
        "exit_semantics_text": (
            "多腿合一：每腿各自持有上限（sh 40 根 4h、lb 不设上限、pn 1 根、ub 4 根 4h）；"
            "sh 腿连续触发按 span 并集叠加 ⇒ 合并仓位无单一持仓上限、也无单一平仓触发价"
        ),
    },
}

REQUIRES = {"fields": ["open", "close"], "warmup_bars": 0}


# ───────────────────────── 注参（唯一入口，无 import / 无文件 IO）─────────────────────────
def _lit(value):
    """参数值 → SQL 字面量。`NAME_M1` 标签由 `_render` 取 `int(value) - 1`（窗口长度 → PRECEDING 数）。"""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(float(value))
    text = str(value).strip()
    # 本文件唯一的字符串参数是日期（trade_start / sh_signal_from）：统一渲染成 `YYYY-MM-DD`
    if len(text) == 8 and text.isdigit():
        return text[:4] + "-" + text[4:6] + "-" + text[6:]
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        return text
    raise ValueError("参数值不是可渲染的字面量（只支持 bool/int/float/日期）：" + repr(value))


def _render(template, params):
    """把 SQL 模板里的 `__TAG__` 全部替换成 `CONFIG["params"][tag.lower()]`。

    * `__<NAME>__`    → 参数原值；
    * `__<NAME>_M1__` → `int(值) - 1`（窗口"长度 N 根" ↔ `ROWS BETWEEN N-1 PRECEDING`）。
    末尾**残留任何 `__` 即报错**（fail-closed：拼错标签不会静默失效）。
    """
    out = template
    for key, value in params.items():
        tag = "__" + str(key).upper() + "__"
        if tag in out:
            out = out.replace(tag, _lit(value))
        tag_m1 = "__" + str(key).upper() + "_M1__"
        if tag_m1 in out:
            out = out.replace(tag_m1, str(int(value) - 1))
    if "__" in out:
        raise ValueError("SQL 模板里还有未替换的占位符（拼错标签 / 参数未声明）")
    return out


# ───────────────────────── 腿开关（四腿独立；缺省全开 = 现状）─────────────────────────
#: 键名固定；`_render` 由它渲染 SQL 里的 `__LEG_*_ON__`（→ `TRUE` / `FALSE`）。
_LEG_ON_KEYS = ("leg_sh_on", "leg_lb_on", "leg_pn_on", "leg_ub_on")


def _leg_flags(params):
    """把 4 个腿开关归一成严格 `bool`，并拦「四腿全关」（= 空策略，必须 fail-closed）。

    * 只接受 JSON `true`/`false`（渲染成 `TRUE`/`FALSE`）与 `0`/`1`（命令行敲数字的宽容）；
      其它类型/值 → `ValueError`：拼错的开关**不许**静默变成"关"，也不许变成一条编译不过的 SQL。
    * 四腿全关 → `ValueError`：空策略没有语义。异常从 `signals()` 抛出 ⇒ `runner` 包成 `BadArgs`
      ⇒ CLI rc=2（bad_args），**不会**退化成"静默跑出空决策"。
    """
    flags = {}
    for key in _LEG_ON_KEYS:
        value = params[key]
        if isinstance(value, bool):
            flags[key] = value
        elif isinstance(value, int) and value in (0, 1):
            flags[key] = bool(value)
        else:
            raise ValueError(f"CONFIG.params[{key!r}] 只接受 true/false（或 0/1），得到 {value!r}")
    if not any(flags.values()):
        raise ValueError(
            "四腿全关 = 空策略：leg_sh_on / leg_lb_on / leg_pn_on / leg_ub_on 至少留一条为 true"
            "（本策略是四腿组合，全关没有语义 ⇒ 拒绝执行）")
    return flags


# ───────────────────────── panic 出口扩展档（动态止损 / 止盈，15m 判定）─────────────────────────
#: **缺省段原文**（= SQL_TEMPLATE 里 plan0..plan2 那一段的逐字副本）：非缺省时用它定位替换点。
_PLAN_ORIG = """    ), plan0 AS (
      SELECT ts_code, t0, r0, sig, prio,
             row_number() OVER (PARTITION BY ts_code ORDER BY t0) AS k
      FROM ev
    ), plan AS (
      -- 阶段7：panic 腿的 adverse 价格止损（持有期内 close <= 入场x(1-stop) 即出场；entry=次根开盘）
      -- ⚠️ 止损扫描深度 = 硬编码 3 根（与 pn_hold_bars 缺省 3 配套）；改 pn_hold_bars 必须同步这 3 个 CASE
      SELECT p.ts_code, p.t0, p.r0, p.sig, p.prio, p.k, po.open AS entry_px,
             least(coalesce(
               CASE WHEN __PN_STOP__ > 0 AND po.open > 0 AND pb1.close <= po.open * (1.0 - __PN_STOP__) THEN p.r0 + 1 END,
               CASE WHEN __PN_STOP__ > 0 AND po.open > 0 AND pb2.close <= po.open * (1.0 - __PN_STOP__) THEN p.r0 + 2 END,
               CASE WHEN __PN_STOP__ > 0 AND po.open > 0 AND pb3.close <= po.open * (1.0 - __PN_STOP__) THEN p.r0 + 3 END,
               p.r0 + __PN_HOLD_BARS__), p.r0 + __PN_HOLD_BARS__) AS r_exit
      FROM plan0 p
      LEFT JOIN b AS po ON po.ts_code = p.ts_code AND po.rn = p.r0 + 1
      LEFT JOIN b AS pb1 ON pb1.ts_code = p.ts_code AND pb1.rn = p.r0 + 1
      LEFT JOIN b AS pb2 ON pb2.ts_code = p.ts_code AND pb2.rn = p.r0 + 2
      LEFT JOIN b AS pb3 ON pb3.ts_code = p.ts_code AND pb3.rn = p.r0 + 3
    ), scan15 AS (
      -- ★pn_stop_grid='15m'：逐 15m 收盘判止损（区间 = 开仓那根 4h 桶起，到 pn_hold_bars 根 4h 后）
      --   entry 成交价 = 开仓后第一根 4h 桶的 open = 该桶第一根 15m 的 open（与 4h 档同一价）
      --   第一个判定点 = entry 那根 15m 的 close（= 15 分钟后，比 4h 档早 3h45m）
      SELECT p.ts_code, p.r0, min(bb.time) AS t_hit
      FROM plan p
      JOIN bars bb
        ON bb.ts_code = p.ts_code
       AND bb.time >= p.t0 + INTERVAL '__GRID_HOURS__ hours'
       AND bb.time <  p.t0 + INTERVAL '__GRID_HOURS__ hours' * (__PN_HOLD_BARS__ + 1)
       AND p.entry_px IS NOT NULL AND p.entry_px > 0
       AND bb.close <= p.entry_px * (1.0 - __PN_STOP__)
      WHERE __PN_STOP_15M__ AND __PN_STOP__ > 0
      GROUP BY 1, 2
    ), plan2 AS (
      -- ★时间口径：t0 / t_exit 一律输出**决策时刻**（引擎 next_open ⇒ 下一根 15m 开盘成交）。
      --   4h 档：桶起点 + pn_phase（= 桶末，与改造前逐位相同）；
      --   15m 档止损触发：触发那根 15m + 15min（= 下一根 15m 开盘）。
      SELECT p.ts_code,
             p.t0 + INTERVAL __PN_PHASE__ SECOND AS t0,
             p.sig, p.prio, p.r_exit, p.k,
             CASE WHEN __PN_STOP_15M__ AND s15.t_hit IS NOT NULL
                  THEN s15.t_hit + INTERVAL '15 minutes'
                  ELSE x2.time + INTERVAL __PN_PHASE__ SECOND END AS t_exit
      FROM plan p
      LEFT JOIN x x2 ON x2.ts_code = p.ts_code AND x2.rn = p.r_exit
      LEFT JOIN scan15 s15 ON s15.ts_code = p.ts_code AND s15.r0 = p.r0
    )"""

#: **扩展档**：动态止损（pct/atr/low）+ 可选止盈（pct 或 rr），**统一 15m 收盘判定**。
#:   · `stop_d` / `low_n` / `atr_w` 全部是 **4h 指标**（动态止损的定义口径，与 pex 一致）；
#:     15m 只是**判定栅格**——两者是两件事，不要混。
#:   · `stop_d <= 0`（前低 ≥ 入场价）⇒ 不扫止损（退化为"只有持满出场"），与 pex 同口径。
_PLAN_EXT_15M = """    ), plan0 AS (
      SELECT ts_code, t0, r0, sig, prio,
             row_number() OVER (PARTITION BY ts_code ORDER BY t0) AS k
      FROM ev
    ), pind AS (
      -- 动态止损的逐根指标（**4h 口径**）：ATR(pn_stop_atr_win) 与「最近 pn_stop_low_win 根 4h 最低价」
      SELECT ts_code, rn, atr_w, low_n
      FROM (
        SELECT ts_code, rn,
               avg(tr) OVER (PARTITION BY ts_code ORDER BY rn
                             ROWS BETWEEN __PN_STOP_ATR_WIN_M1__ PRECEDING AND CURRENT ROW) AS atr_w,
               min(low) OVER (PARTITION BY ts_code ORDER BY rn
                              ROWS BETWEEN __PN_STOP_LOW_WIN_M1__ PRECEDING AND CURRENT ROW) AS low_n
        FROM (
          SELECT ts_code, rn, low,
                 greatest(high - low,
                          abs(high - lag(close) OVER (PARTITION BY ts_code ORDER BY rn)),
                          abs(low  - lag(close) OVER (PARTITION BY ts_code ORDER BY rn))) AS tr
          FROM b
        )
      )
    ), pent AS (
      -- 止损距离（占入场价比例）0 = pct / 1 = mult×ATR/入场 / 2 = 1 − 最近N根最低/入场
      SELECT p.ts_code, p.t0, p.r0, p.sig, p.prio, p.k, po.open AS entry_px,
             CASE WHEN __PN_STOP_MODE_CODE__ = 1 AND po.open > 0 AND i.atr_w IS NOT NULL
                       THEN __PN_STOP_ATR_MULT__ * i.atr_w / po.open
                  WHEN __PN_STOP_MODE_CODE__ = 2 AND po.open > 0 AND i.low_n IS NOT NULL
                       THEN 1.0 - i.low_n / po.open
                  WHEN __PN_STOP_MODE_CODE__ = 0 THEN __PN_STOP__
             END AS stop_d,
             CAST(__PN_TP_PCT__ AS DOUBLE) AS tp_pct,
             CAST(__PN_TP_RR__ AS DOUBLE) AS tp_rr
      FROM plan0 p
      LEFT JOIN b AS po ON po.ts_code = p.ts_code AND po.rn = p.r0 + 1
      LEFT JOIN pind AS i ON i.ts_code = p.ts_code AND i.rn = p.r0
    ), pscan15 AS (
      -- ★15m 判定栅格：止损 / 止盈各取**最早的 15m 收盘触发时刻**
      --   ⚠️ 扫描区间 = [t0+4h, t0+4h*(hold+1))：起 = 开仓那根 15m（其 close 是第一个判定点），
      --      止 = 持满 hold 根 4h 的时刻 —— 与 4h 档"满额出场"同一时刻（hold=1 时两者都是 t0+7h45m）
      SELECT e.ts_code, e.t0, e.r0, e.sig, e.prio, e.k, e.entry_px, e.stop_d, e.tp_pct, e.tp_rr,
             min(CASE WHEN e.stop_d > 0 AND e.entry_px > 0
                       AND bb.close <= e.entry_px * (1.0 - e.stop_d) THEN bb.time END) AS t_stop,
             min(CASE WHEN e.entry_px > 0 AND (
                            (e.tp_pct > 0 AND bb.close >= e.entry_px * (1.0 + e.tp_pct))
                         OR (e.tp_rr > 0 AND e.stop_d > 0
                             AND bb.close >= e.entry_px * (1.0 + e.tp_rr * e.stop_d)))
                      THEN bb.time END) AS t_tp
      FROM pent e
      LEFT JOIN bars bb
        ON bb.ts_code = e.ts_code
       AND bb.time >= e.t0 + INTERVAL '__GRID_HOURS__ hours'
       AND bb.time <  e.t0 + INTERVAL '__GRID_HOURS__ hours' * (__PN_HOLD_BARS__ + 1)
      GROUP BY 1,2,3,4,5,6,7,8,9,10
    ), plan2 AS (
      -- 出场 = min(止损、止盈、持满)，三者都是**决策时刻**口径（触发 15m + 15min = 下一根 15m 开盘）
      SELECT p.ts_code,
             p.t0 + INTERVAL __PN_PHASE__ SECOND AS t0,
             p.sig, p.prio, 0 AS r_exit, p.k,
             least(
               coalesce(p.t_stop + INTERVAL '15 minutes',
                        p.t0 + INTERVAL '__GRID_HOURS__ hours' * __PN_HOLD_BARS__ + INTERVAL __PN_PHASE__ SECOND),
               coalesce(p.t_tp + INTERVAL '15 minutes',
                        p.t0 + INTERVAL '__GRID_HOURS__ hours' * __PN_HOLD_BARS__ + INTERVAL __PN_PHASE__ SECOND),
               p.t0 + INTERVAL '__GRID_HOURS__ hours' * __PN_HOLD_BARS__ + INTERVAL __PN_PHASE__ SECOND
             ) AS t_exit
      FROM pscan15 p
    )"""

#: **扩展档（4h 判定）**：动态止损 + 可选止盈，逐 **4h 收盘**扫描 `r0+1 .. r0+pn_hold_bars`。
#: 语义与 `MagicR5_panic止盈止损_20261107/_载体/crypto_magic_r5_pex.py` 的 ext 段**同源**
#: （该语义已由 REQ-20261107-11 的 `LOW_FULL` run +3524.49% 验证）。本文件只把它接到
#: 统一的 plan2 接口（t0 / t_exit 一律输出**决策时刻**）上。
_PLAN_EXT_4H = """    ), plan0 AS (
      SELECT ts_code, t0, r0, sig, prio,
             row_number() OVER (PARTITION BY ts_code ORDER BY t0) AS k
      FROM ev
    ), pind AS (
      -- 动态止损的逐根指标（4h 口径）：ATR(pn_stop_atr_win) 与「最近 pn_stop_low_win 根 4h 最低价」
      SELECT ts_code, rn, atr_w, low_n
      FROM (
        SELECT ts_code, rn,
               avg(tr) OVER (PARTITION BY ts_code ORDER BY rn
                             ROWS BETWEEN __PN_STOP_ATR_WIN_M1__ PRECEDING AND CURRENT ROW) AS atr_w,
               min(low) OVER (PARTITION BY ts_code ORDER BY rn
                              ROWS BETWEEN __PN_STOP_LOW_WIN_M1__ PRECEDING AND CURRENT ROW) AS low_n
        FROM (
          SELECT ts_code, rn, low,
                 greatest(high - low,
                          abs(high - lag(close) OVER (PARTITION BY ts_code ORDER BY rn)),
                          abs(low  - lag(close) OVER (PARTITION BY ts_code ORDER BY rn))) AS tr
          FROM b
        )
      )
    ), pent AS (
      SELECT p.ts_code, p.t0, p.r0, p.sig, p.prio, p.k, po.open AS entry_px,
             CASE WHEN __PN_STOP_MODE_CODE__ = 1 AND po.open > 0 AND i.atr_w IS NOT NULL
                       THEN __PN_STOP_ATR_MULT__ * i.atr_w / po.open
                  WHEN __PN_STOP_MODE_CODE__ = 2 AND po.open > 0 AND i.low_n IS NOT NULL
                       THEN 1.0 - i.low_n / po.open
                  WHEN __PN_STOP_MODE_CODE__ = 0 THEN __PN_STOP__
             END AS stop_d,
             CAST(__PN_TP_PCT__ AS DOUBLE) AS tp_pct,
             CAST(__PN_TP_RR__ AS DOUBLE) AS tp_rr
      FROM plan0 p
      LEFT JOIN b AS po ON po.ts_code = p.ts_code AND po.rn = p.r0 + 1
      LEFT JOIN pind AS i ON i.ts_code = p.ts_code AND i.rn = p.r0
    ), pscan AS (
      -- 逐根 4h 扫描 r0+1 .. r0+pn_hold_bars（= 注册文件那 3 个 CASE 的通用写法）
      SELECT e.ts_code, e.t0, e.r0, e.sig, e.prio, e.k, e.entry_px, e.stop_d,
             min(CASE WHEN e.stop_d > 0 AND e.entry_px > 0
                       AND bb.close <= e.entry_px * (1.0 - e.stop_d) THEN bb.rn END) AS r_stop,
             min(CASE WHEN e.entry_px > 0 AND (
                            (e.tp_pct > 0 AND bb.close >= e.entry_px * (1.0 + e.tp_pct))
                         OR (e.tp_rr > 0 AND e.stop_d > 0
                             AND bb.close >= e.entry_px * (1.0 + e.tp_rr * e.stop_d)))
                      THEN bb.rn END) AS r_tp
      FROM pent e
      LEFT JOIN b AS bb
        ON bb.ts_code = e.ts_code AND bb.rn BETWEEN e.r0 + 1 AND e.r0 + __PN_HOLD_BARS__
      GROUP BY e.ts_code, e.t0, e.r0, e.sig, e.prio, e.k, e.entry_px, e.stop_d
    ), plan AS (
      -- 出场根 = min(止损根, 止盈根, 持满根)；同一根上止损与止盈不可能同时成立（止损价 < 入场价 < 止盈价）
      SELECT s.ts_code, s.t0, s.sig, s.prio, s.k, s.entry_px, s.stop_d,
             least(coalesce(s.r_stop, s.r0 + __PN_HOLD_BARS__),
                   coalesce(s.r_tp,   s.r0 + __PN_HOLD_BARS__),
                   s.r0 + __PN_HOLD_BARS__) AS r_exit
      FROM pscan s
    ), plan2 AS (
      -- 统一接口：t0 / t_exit 都是**决策时刻**（4h 桶末 = 桶起点 + pn_phase）
      SELECT p.ts_code,
             p.t0 + INTERVAL __PN_PHASE__ SECOND AS t0,
             p.sig, p.prio, p.r_exit, p.k,
             x2.time + INTERVAL __PN_PHASE__ SECOND AS t_exit
      FROM plan p
      LEFT JOIN x x2 ON x2.ts_code = p.ts_code AND x2.rn = p.r_exit
    )"""

# ───────────────────────── 信号 SQL（唯一一份；参数由 _render 注入）─────────────────────────────────
#: `panic_span` 定义在这条注释**之前**（fail-closed 探针的截点，见 `_span_probe_sql`）。
_SPAN_PROBE_MARK = "    -- ── 调度层 ①：合并成候选集（每腿每 bar 一行）──"
SQL_TEMPLATE = """WITH
    -- 15m 栅格迁移层：把 15m bar 精确重采样成 4h bar（实测 OHLCV 逐位相同 10440/10440）
    b4 AS (
      SELECT ts_code,
             time_bucket(INTERVAL '__GRID_HOURS__ hours', time) AS time,
             arg_min(open, time)   AS open,
             max(high)             AS high,
             min(low)              AS low,
             arg_max(close, time)  AS close,
             sum(vol)              AS vol,
             sum(amount)           AS amount,
             arg_max(funding_3d, time) AS funding_3d
      FROM bars
      GROUP BY ts_code, time_bucket(INTERVAL '__GRID_HOURS__ hours', time)
    ),
    -- ═══ 腿「sh」 ← crypto_bear_rally_fade_4h.py@a14cdf528c8498a3（跨腿 prio=-1000.0）
    --     槽位预算：版本B 由调度层 sh_frac × sh_lev 给出（腿内不再输出仓位列）
     sh_s AS (
WITH b AS (
      SELECT ts_code, time, open, high, low, close, amount,
             row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn
      FROM b4
    ), f1 AS (
      SELECT ts_code, time, open, close, rn, amount,
             avg(close) OVER (PARTITION BY ts_code ORDER BY rn
                              ROWS BETWEEN __SH_MA_WIN_M1__ PRECEDING AND CURRENT ROW) AS ma_t,
             close / lag(close, __SH_MOM_BARS__) OVER (PARTITION BY ts_code ORDER BY rn) - 1.0 AS ret5,
             count(*) OVER (PARTITION BY ts_code) AS n_bars,
             avg(amount) OVER (PARTITION BY ts_code ORDER BY rn
                                    ROWS BETWEEN __SH_QV_WIN_M1__ PRECEDING AND CURRENT ROW) * __SH_QV_BARS_PER_DAY__ AS qv20
      FROM b
    ), g AS (
      -- 原设计里的 atr20 / atr_base（ATR 自适应定仓）恒不生效（`0 > 0`）且该列被调度层覆盖 ⇒ 已删
      SELECT ts_code, time, open, close, rn, amount, qv20, ma_t, ret5, n_bars,
             CASE WHEN ret5 >= __SH_RALLY_TH__ AND close < ma_t AND qv20 >= __SH_QV_MIN__ AND rn >= __SH_MIN_RN__ THEN 1 ELSE 0 END AS trig
      FROM f1
      WHERE ma_t IS NOT NULL AND ret5 IS NOT NULL AND qv20 IS NOT NULL
    ), ent AS (
      -- 原 `day_rank`（当日名次）+ `WHERE day_rank <= 999999` 是 compose 残留：名次无人读、上限恒真 ⇒ 已删
      SELECT g.ts_code, g.rn AS ev_rn, g.ret5 AS ev_ret5, n.open AS entry_px
      FROM g JOIN g AS n ON n.ts_code = g.ts_code AND n.rn = g.rn + 1
      WHERE g.trig = 1
    ), path AS (
      SELECT e.ts_code, e.ev_rn, e.entry_px, p.rn, p.close
      FROM ent e JOIN g p ON p.ts_code = e.ts_code AND p.rn BETWEEN e.ev_rn + 1 AND e.ev_rn + __SH_HOLD_BARS__
    ), ex AS (
      -- 出口：① 9% 价格目标  ② 20% adverse 止损
      --（原第三条 `0.0 > 0 AND …` 的 ATR 目标项恒假 ⇒ 已删）
      SELECT ts_code, ev_rn, min(rn) AS exit_rn
      FROM path
      WHERE close <= entry_px * (1.0 - __SH_TARGET__)
         OR close >= entry_px * (1.0 + __SH_STOP__)
      GROUP BY ts_code, ev_rn
    ), span AS (
      SELECT e.ts_code, e.ev_rn, e.ev_ret5,
             least(coalesce(x.exit_rn, e.ev_rn + __SH_HOLD_BARS__), e.ev_rn + __SH_HOLD_BARS__) AS end_rn
      FROM ent e LEFT JOIN ex x ON x.ts_code = e.ts_code AND x.ev_rn = e.ev_rn
    ), cover AS (
      SELECT s.ts_code, p.rn, max(s.ev_ret5) AS ev_ret5
      FROM span s JOIN g p ON p.ts_code = s.ts_code AND p.rn >= s.ev_rn AND p.rn < s.end_rn
      GROUP BY s.ts_code, p.rn
    )
    , sh_sel AS (
    SELECT g.ts_code, g.time,
           CAST(CASE WHEN g.time >= TIMESTAMP '__SH_SIGNAL_FROM__' AND c.rn IS NOT NULL THEN -1 ELSE 0 END AS INTEGER) AS signal,
           -coalesce(c.ev_ret5, 0.0) AS prio,
           -- 流动性分档乘数：乘在**保证金 frac** 上（缺省 sh_liq_mult = 1.0 ⇒ 恒 1.0，与重构前完全一致）
           CASE WHEN g.qv20 >= __SH_LIQ_QV_TH__ THEN __SH_LIQ_MULT__ ELSE 1.0 END AS liq_mult,
           -- 入场价锚 = **下一根 4h 的开盘**（= 引擎实际成交那根；旧口径的止损谓词用的就是它）
           lead(g.open) OVER (PARTITION BY g.ts_code ORDER BY g.rn) AS nxt_open
    FROM g LEFT JOIN cover c ON c.ts_code = g.ts_code AND c.rn = g.rn
    )
    SELECT ts_code, time, signal, prio, liq_mult,
           -- 🔴 空头腿：**止损在价格上方** ⇒ × (1 + stop)；方向符号在 SQL 内算完，不在下游乘
           CASE WHEN signal = -1 AND nxt_open IS NOT NULL AND nxt_open > 0
                THEN nxt_open * (1.0 + __SH_STOP__) END AS stop_px
    FROM sh_sel ORDER BY time, ts_code
    )
    -- ═══ 腿「lb」 ← crypto_boll_lb_4h.py@544a733eff9134e2（跨腿 prio=-100.0）
    , lb_s AS (
WITH base AS (
      SELECT ts_code, time, open, close, funding_3d,
             row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn,
             avg(close) OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN __LB_WIN_M1__ PRECEDING AND CURRENT ROW) AS ma20,
             stddev_samp(close) OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN __LB_WIN_M1__ PRECEDING AND CURRENT ROW) AS sd20,
             -- ★入场闸 E1：触发根 4h 涨跌幅的分母（上一根 4h 收盘）
             lag(close, 1) OVER (PARTITION BY ts_code ORDER BY time) AS close_1
      FROM b4
    ), r AS (
      SELECT ts_code, time, open, close, rn, ma20, funding_3d,
             close_1,
             (ma20 - __LB_SD_MULT__ * sd20) / NULLIF(close, 0) AS ratio
      FROM base WHERE ma20 IS NOT NULL AND sd20 IS NOT NULL
    ), t AS (
      -- 逐根事实：触发闸（含资金费拥挤闸的 NULL fail-closed）/ 回中轨 / 下一根开盘（= 引擎 next_open 成交价）
      SELECT q.ts_code, q.time, q.open, q.close, q.rn, q.ma20, q.ratio,
             -- ★入场闸 E1：触发根 4h 涨跌幅 close/lag(close,1)-1 <= lb_entry_r1_min 时不接（NULL 视为不接）
             CASE WHEN q.ratio >= __LB_RATIO_MIN__ AND q.funding_3d IS NOT NULL AND q.funding_3d <= __LB_FUNDING_MAX__
                   AND q.close_1 IS NOT NULL AND q.close / NULLIF(q.close_1, 0) - 1.0 >= __LB_ENTRY_R1_MIN__ THEN 1 ELSE 0 END AS trig,
             CASE WHEN q.close >= q.ma20 THEN 1 ELSE 0 END AS back_above,
             n.open AS next_open
      FROM r q LEFT JOIN base n ON n.ts_code = q.ts_code AND n.rn = q.rn + 1
    ), w AS (
      SELECT t.*,
             max(CASE WHEN trig = 1 THEN rn END) OVER (PARTITION BY ts_code ORDER BY rn
                 ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS last_trig_rn,
             min(CASE WHEN trig = 1 THEN rn END) OVER (PARTITION BY ts_code ORDER BY rn
                 ROWS BETWEEN 1 FOLLOWING AND UNBOUNDED FOLLOWING) AS nxt_trig_rn,
             min(CASE WHEN back_above = 1 THEN rn END) OVER (PARTITION BY ts_code ORDER BY rn
                 ROWS BETWEEN 1 FOLLOWING AND UNBOUNDED FOLLOWING) AS nxt_back_rn
      FROM t
    ), tg AS (
      -- 持有游程只可能从「触发根」开始 ⇒ 游程状态机只在稀疏触发表上递归
      SELECT ts_code, rn, next_open, nxt_back_rn, nxt_trig_rn, ma20
      FROM w WHERE trig = 1
    ), backp AS (
      -- 出场目标改造（lb_exit_profit_only / lb_exit_ma_anchor）：重算「回中轨」出场根
      --   两开关都关 = nxt_back_rn（与改造前逐位一致）
      --   安全阀：400 根 4h 内没有新的回中轨 ⇒ 以 rn+400 为界（样本内不约束，只防"永不出口"）
      SELECT g.ts_code, g.rn,
             CASE WHEN __LB_EXIT_PROFIT_ONLY__ THEN coalesce(pb.rn2, g.rn + 400)
                  WHEN __LB_EXIT_MA_ANCHOR__   THEN coalesce(mb.rn2, g.rn + 400)
                  ELSE coalesce(g.nxt_back_rn, 1000000000) END AS back_exit_rn
      FROM tg g
      LEFT JOIN (
        SELECT b.ts_code, b.rn AS rn1, min(z.rn) AS rn2
        FROM tg b JOIN w z ON z.ts_code = b.ts_code AND z.rn > b.rn AND z.rn <= b.rn + 400
         AND z.back_above = 1 AND b.next_open IS NOT NULL AND b.next_open > 0 AND z.close > b.next_open
        GROUP BY 1, 2
      ) pb ON pb.ts_code = g.ts_code AND pb.rn1 = g.rn
      LEFT JOIN (
        SELECT b.ts_code, b.rn AS rn1, min(z.rn) AS rn2
        FROM tg b JOIN w z ON z.ts_code = b.ts_code AND z.rn > b.rn AND z.rn <= b.rn + 400
         AND b.ma20 IS NOT NULL AND z.close >= b.ma20
        GROUP BY 1, 2
      ) mb ON mb.ts_code = g.ts_code AND mb.rn1 = g.rn
    ), bnd AS (
      -- 搜索终点：min(回中轨出场根, 触发根+400)
      SELECT b.ts_code, b.rn, g.next_open, b.back_exit_rn,
             least(b.back_exit_rn, b.rn + 400) AS scan_rn
      FROM backp b JOIN tg g ON g.ts_code = b.ts_code AND g.rn = b.rn
    ), astop AS (
      -- (1) 4h 栅格：逐 4h 收盘判「首次触发锚定」止损（= 上一轮 V2 唯一有效项，口径不变）
      SELECT g.ts_code, g.rn, min(z.rn) AS stop_rn
      FROM bnd g JOIN w z
        ON z.ts_code = g.ts_code AND z.rn > g.rn AND z.rn <= g.scan_rn
       AND g.next_open IS NOT NULL AND g.next_open > 0
       AND z.close <= g.next_open * (1.0 - __LB_STOP__)
      GROUP BY 1, 2
    ), bmin AS (
      -- 每个 (标的, 4h 桶) 的 15m 最低收盘（15m 档定位破位桶用；缺省档只多算一次聚合，不改任何语义）
      SELECT b2.ts_code, b2.rn, min(bb.close) AS lo
      FROM bars bb JOIN base b2 ON b2.ts_code = bb.ts_code
        AND b2.time = time_bucket(INTERVAL '__GRID_HOURS__ hours', bb.time)
      GROUP BY 1, 2
    ), s15b AS (
      SELECT g.ts_code, g.rn, g.next_open, min(m.rn) AS t15_rn
      FROM bnd g JOIN bmin m
        ON m.ts_code = g.ts_code AND m.rn > g.rn AND m.rn <= g.scan_rn
       AND g.next_open IS NOT NULL AND g.next_open > 0
       AND m.lo <= g.next_open * (1.0 - __LB_STOP__)
      WHERE __LB_STOP_15M__
      GROUP BY 1, 2, 3
    ), s15 AS (
      -- (2) 15m 栅格（lb_stop_15m）：逐 15m 收盘判同一个锚定止损 ⇒ 急跌不再"一根 4h 跳过止损线"
      --   两步扫描（第一步：先按 4h 桶求 15m 最低收盘，定位首个破位桶；第二步：只在该桶 16 根里找首根破位）
      --   一步式直接范围连 15m 表会把 DuckDB 打爆（2026-11-09 实测 5.5GiB/5.5GiB OOM）。
      SELECT s.ts_code, s.rn, min(bb.time) AS t_hit
      FROM s15b s
      JOIN base e  ON e.ts_code = s.ts_code AND e.rn = s.t15_rn
      JOIN bars bb ON bb.ts_code = s.ts_code
        AND bb.time >= e.time
        AND bb.time <= e.time + INTERVAL '13500 seconds'
       AND bb.close <= s.next_open * (1.0 - __LB_STOP__)
      WHERE __LB_STOP_15M__
      GROUP BY 1, 2
    ), x15b AS (
      -- 15m 止损根的 4h 桶号（游程终点要用桶号；成交时刻用 15m 根标签）
      SELECT s.ts_code, s.rn, s.t_hit, b2.rn AS t15_rn
      FROM s15 s JOIN base b2 ON b2.ts_code = s.ts_code
        AND b2.time = time_bucket(INTERVAL '__GRID_HOURS__ hours', s.t_hit)
    ), em AS (
      -- 每个触发根的出场 = min(回中轨, 4h 止损, 15m 止损)
      SELECT g.ts_code, g.rn, g.next_open,
             least(g.back_exit_rn,
                   coalesce(a.stop_rn, 1000000000),
                   coalesce(x.t15_rn, 1000000000)) AS exit_rn,
             x.t_hit AS t15_time
      FROM bnd g
      LEFT JOIN astop a ON a.ts_code = g.ts_code AND a.rn = g.rn
      LEFT JOIN x15b x ON x.ts_code = g.ts_code AND x.rn = g.rn
    ), pos AS (
      -- 游程序列（每标的每轮前进一个游程）：下一个游程起点 = 本游程出场根之后的第一根触发
      WITH RECURSIVE rec AS (
        SELECT e.ts_code, e.rn AS run_start_rn, e.exit_rn, e.t15_time, nt.nxt_trig_rn AS next_start_rn
        FROM em e JOIN (SELECT ts_code, min(rn) AS rn FROM em GROUP BY 1) f0
          ON f0.ts_code = e.ts_code AND f0.rn = e.rn
        LEFT JOIN w nt ON nt.ts_code = e.ts_code AND nt.rn = e.exit_rn
        UNION ALL
        SELECT r.ts_code, e.rn, e.exit_rn, e.t15_time, nt.nxt_trig_rn
        FROM rec r
        JOIN em e ON e.ts_code = r.ts_code AND e.rn = r.next_start_rn
        LEFT JOIN w nt ON nt.ts_code = e.ts_code AND nt.rn = e.exit_rn
      )
      SELECT ts_code, run_start_rn, exit_rn, t15_time FROM rec
    ), held AS (
      -- 持仓区间 = [游程起点, 出场根)：出场根那根 signal=0（引擎 next_open 平仓）
      -- 相位（桶起点 -> 桶末 15m）在本层加，调度层不再加（15m 止损要在桶中间出决策）
      SELECT x.ts_code, x.time + INTERVAL __LB_PHASE__ SECOND AS time, x.ratio AS prio,
             max(CASE WHEN p.run_start_rn IS NOT NULL THEN 1 ELSE 0 END) AS signal
      FROM w x LEFT JOIN pos p
        ON p.ts_code = x.ts_code AND x.rn >= p.run_start_rn AND x.rn < p.exit_rn
      WHERE x.time >= TIMESTAMP '__TRADE_START__'
      GROUP BY 1, 2, 3
    ), t15exit AS (
      -- 15m 止损的出场决策戳（= 触发那根 15m 的标签 ⇒ 引擎在下一根 15m 开盘成交）
      SELECT p.ts_code, p.t15_time AS time, CAST(-1.0 AS DOUBLE) AS prio
      FROM pos p
      WHERE p.t15_time IS NOT NULL AND p.t15_time >= TIMESTAMP '__TRADE_START__'
    )
    SELECT ts_code, time, signal, prio FROM (
      SELECT ts_code, time, signal, prio FROM held
      UNION ALL
      SELECT ts_code, time, 0 AS signal, prio FROM t15exit
    )
    ORDER BY time, ts_code
    )
    -- ═══ 腿「panic」 ← crypto_panic_4h.py@949fce4d50618e90（跨腿 prio=0.0）
    , panic_s AS (
WITH RECURSIVE b AS (
      SELECT ts_code, time, open, high, low, close, vol,
             row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn
      FROM b4
    ), y AS (
      SELECT ts_code, time, close, rn, vol,
             close/lag(close,1) OVER (PARTITION BY ts_code ORDER BY time) - 1 AS r1,
             close/lag(close,3) OVER (PARTITION BY ts_code ORDER BY time) - 1 AS r3
      FROM b
    ), x AS (
      SELECT ts_code, time, close, rn, r1, r3,
             stddev_samp(r1) OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN __PN_SIG_WIN_M1__ PRECEDING AND CURRENT ROW) AS sig,
             vol/avg(vol) OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN __PN_VOL_WIN_M1__ PRECEDING AND CURRENT ROW) AS volr
      FROM y
    ), ev AS (
      SELECT ts_code, time AS t0, rn AS r0, sig,
             (CASE WHEN r1 <= __PN_R1_TH__ THEN __PN_SEVERE_MULT__ ELSE 1.0 END * ABS(COALESCE(r3, r1))) AS prio
      FROM x
      -- `volr >= 0.0` 直白化：volr = vol/avg(vol) 非负 ⇒ 原写法真正过滤的是 NULL（0/0 或空分母）
      WHERE r1 IS NOT NULL AND time >= TIMESTAMP '__TRADE_START__' AND ((r1 <= __PN_R1_TH__) OR (r3 <= __PN_R3_TH__)) AND volr IS NOT NULL

    ), plan0 AS (
      SELECT ts_code, t0, r0, sig, prio,
             row_number() OVER (PARTITION BY ts_code ORDER BY t0) AS k
      FROM ev
    ), plan AS (
      -- 阶段7：panic 腿的 adverse 价格止损（持有期内 close <= 入场x(1-stop) 即出场；entry=次根开盘）
      -- ⚠️ 止损扫描深度 = 硬编码 3 根（与 pn_hold_bars 缺省 3 配套）；改 pn_hold_bars 必须同步这 3 个 CASE
      SELECT p.ts_code, p.t0, p.r0, p.sig, p.prio, p.k, po.open AS entry_px,
             least(coalesce(
               CASE WHEN __PN_STOP__ > 0 AND po.open > 0 AND pb1.close <= po.open * (1.0 - __PN_STOP__) THEN p.r0 + 1 END,
               CASE WHEN __PN_STOP__ > 0 AND po.open > 0 AND pb2.close <= po.open * (1.0 - __PN_STOP__) THEN p.r0 + 2 END,
               CASE WHEN __PN_STOP__ > 0 AND po.open > 0 AND pb3.close <= po.open * (1.0 - __PN_STOP__) THEN p.r0 + 3 END,
               p.r0 + __PN_HOLD_BARS__), p.r0 + __PN_HOLD_BARS__) AS r_exit
      FROM plan0 p
      LEFT JOIN b AS po ON po.ts_code = p.ts_code AND po.rn = p.r0 + 1
      LEFT JOIN b AS pb1 ON pb1.ts_code = p.ts_code AND pb1.rn = p.r0 + 1
      LEFT JOIN b AS pb2 ON pb2.ts_code = p.ts_code AND pb2.rn = p.r0 + 2
      LEFT JOIN b AS pb3 ON pb3.ts_code = p.ts_code AND pb3.rn = p.r0 + 3
    ), scan15 AS (
      -- ★pn_stop_grid='15m'：逐 15m 收盘判止损（区间 = 开仓那根 4h 桶起，到 pn_hold_bars 根 4h 后）
      --   entry 成交价 = 开仓后第一根 4h 桶的 open = 该桶第一根 15m 的 open（与 4h 档同一价）
      --   第一个判定点 = entry 那根 15m 的 close（= 15 分钟后，比 4h 档早 3h45m）
      SELECT p.ts_code, p.r0, min(bb.time) AS t_hit
      FROM plan p
      JOIN bars bb
        ON bb.ts_code = p.ts_code
       AND bb.time >= p.t0 + INTERVAL '__GRID_HOURS__ hours'
       AND bb.time <  p.t0 + INTERVAL '__GRID_HOURS__ hours' * (__PN_HOLD_BARS__ + 1)
       AND p.entry_px IS NOT NULL AND p.entry_px > 0
       AND bb.close <= p.entry_px * (1.0 - __PN_STOP__)
      WHERE __PN_STOP_15M__ AND __PN_STOP__ > 0
      GROUP BY 1, 2
    ), plan2 AS (
      -- ★时间口径：t0 / t_exit 一律输出**决策时刻**（引擎 next_open ⇒ 下一根 15m 开盘成交）。
      --   4h 档：桶起点 + pn_phase（= 桶末，与改造前逐位相同）；
      --   15m 档止损触发：触发那根 15m + 15min（= 下一根 15m 开盘）。
      SELECT p.ts_code,
             p.t0 + INTERVAL __PN_PHASE__ SECOND AS t0,
             p.sig, p.prio, p.r_exit, p.k,
             CASE WHEN __PN_STOP_15M__ AND s15.t_hit IS NOT NULL
                  THEN s15.t_hit + INTERVAL '15 minutes'
                  ELSE x2.time + INTERVAL __PN_PHASE__ SECOND END AS t_exit
      FROM plan p
      LEFT JOIN x x2 ON x2.ts_code = p.ts_code AND x2.rn = p.r_exit
      LEFT JOIN scan15 s15 ON s15.ts_code = p.ts_code AND s15.r0 = p.r0
    ), walk AS (
      SELECT ts_code, k, t0, r_exit, t_exit, t_exit AS last_exit, sig, prio, TRUE AS kept
      FROM plan2 WHERE k = 1
      UNION ALL
      SELECT n.ts_code, n.k, n.t0, n.r_exit, n.t_exit,
             CASE WHEN n.t0 > w.last_exit THEN n.t_exit ELSE w.last_exit END,
             n.sig, n.prio, (n.t0 > w.last_exit)
      FROM walk w JOIN plan2 n ON n.ts_code = w.ts_code AND n.k = w.k + 1
    ), kept0 AS (SELECT ts_code, t0, t_exit, sig, prio FROM walk WHERE kept),
    -- ★pn_max_conc：并发限仓（**在线贪心**，不是事后过滤）
    --   状态 = 活跃仓位的出场时刻列表 `act`（每步先剔除已到期的 t_exit <= 本事件 t0），
    --   剩余个数 ≥ N 则本事件整笔丢弃（不进 raw ⇒ 不开仓、也不产生平仓行）。
    --   ⚠️ 为什么必须放进递归：丢一个事件会改变后续事件的并发数，事后 `WHERE` 过滤做不到。
    --   ⚠️ 扩展性：事件数 = 递归步数（本策略全窗 800 步，毫秒级）；若将来上万步需换算法。
    cap_in AS (
      SELECT ts_code, t0, t_exit, sig, prio,
             row_number() OVER (ORDER BY t0, ts_code) AS g
      FROM kept0
    ), cap_walk AS (
      SELECT g, ts_code, t0, t_exit, sig, prio, TRUE AS keep2, list_value(t_exit) AS act
      FROM cap_in WHERE g = 1
      UNION ALL
      SELECT n.g, n.ts_code, n.t0, n.t_exit, n.sig, n.prio,
             (CASE WHEN __PN_MAX_CONC__ = 0 THEN TRUE
                   ELSE len(list_filter(w.act, z -> z > n.t0)) < __PN_MAX_CONC__ END) AS keep2,
             CASE WHEN (CASE WHEN __PN_MAX_CONC__ = 0 THEN TRUE
                             ELSE len(list_filter(w.act, z -> z > n.t0)) < __PN_MAX_CONC__ END)
                  THEN list_append(list_filter(w.act, z -> z > n.t0), n.t_exit)
                  ELSE list_filter(w.act, z -> z > n.t0) END AS act
      FROM cap_walk w JOIN cap_in n ON n.g = w.g + 1
    ), kept AS (
      SELECT ts_code, t0, t_exit, sig, prio FROM cap_walk WHERE keep2
    ),
    raw AS (
      -- 腿内逆 σ 定仓（0.06×LEAST(2,GREATEST(.5,.04/sig))）从未被调度层读取 ⇒ 已删（sig 保留为诊断量）
      -- ★signal=1 行带出该事件的持仓终点 t_exit（**不新增行**；供 pn_exit_own 的 panic_span 用）
      SELECT ts_code, t0 AS time, 1 AS signal, prio, t_exit FROM kept
      UNION ALL
      SELECT ts_code, t_exit AS time, 0 AS signal, prio, CAST(NULL AS TIMESTAMP) AS t_exit FROM kept
    ), ranked AS (
      SELECT *, row_number() OVER (PARTITION BY time, signal ORDER BY prio DESC, ts_code) AS ord FROM raw
    )
    , pn_sel AS (
    SELECT r.ts_code, r.time, r.signal, r.prio, r.t_exit, p.entry_px
    FROM ranked r
    -- 入场价锚 = plan.entry_px（开仓后第一根 4h 桶的 open）；plan.t0 是**相位之前**的桶起点
    -- ⚠️ 必须先聚合成「每 (标的, 决策时刻) 一行」再 JOIN：plan 一行一次事件，
    --    直接 JOIN 在极端情况下（同标的同刻多事件）会把 ranked 的行放大 ⇒ 腿账本份额翻倍
    --    （实测 WLDUSDT 腿份额合计 26116 ≠ 账本 7749，引擎 fail-closed 拒绝继续）。
    LEFT JOIN (SELECT ts_code,
                      t0 + INTERVAL __PN_PHASE__ SECOND AS t0s,
                      max(entry_px) AS entry_px
               FROM plan GROUP BY 1, 2) p
           ON p.ts_code = r.ts_code AND p.t0s = r.time
    WHERE r.signal = 0 OR r.ord <= __PN_RANK_CAP__
    )
    SELECT ts_code, time, signal, prio, t_exit,
           -- 🔴 多头腿：止损在价格下方 ⇒ × (1 - stop)。
           --    ⚠️ `pn_stop_mode='pct'` ⇒ 止损幅度恒 = `__PN_STOP__`（0.20）；
           --    若将来切到 `atr`/`low` 档，这里必须改用该档算出的 `stop_d`，不能继续写死。
           CASE WHEN signal = 1 AND entry_px IS NOT NULL AND entry_px > 0
                THEN entry_px * (1.0 - __PN_STOP__) END AS stop_px
    FROM pn_sel ORDER BY time, ts_code
    )
    -- ═══ 腿「ub」 ← crypto_boll_ub_4h_v2.py@39f1a586006834e1（跨腿 prio=100.0）
    , ub_s AS (
WITH base AS (
      SELECT ts_code, time, open, high, low, close, amount,
             avg(close)         OVER wb  AS ma_b,
             stddev_samp(close) OVER wb  AS sd_b,
             avg(close)         OVER w50 AS ma50,
             avg(amount)        OVER w60 AS amt_lb
      FROM b4
      WINDOW wb  AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN __UB_BOLL_WIN_M1__ PRECEDING AND CURRENT ROW),
             w50 AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN __UB_MA_WIN_M1__ PRECEDING AND CURRENT ROW),
             w60 AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN __UB_AMT_WIN_M1__ PRECEDING AND CURRENT ROW)
    ), mk AS (
      SELECT *, avg(CASE WHEN ma50 IS NOT NULL AND close > ma50 THEN 1.0 ELSE 0.0 END)
                   OVER (PARTITION BY time) AS breadth
      FROM base
    ), sg AS (
      -- 原 `(3.0 <= 0 OR …)` 前的恒假项已删；**但这个流动性闸本来是活的**（本根成交额 ≥ k×均值）
      SELECT *, CASE WHEN ma_b IS NOT NULL AND sd_b IS NOT NULL AND close > 0
                      AND (ma_b + __UB_BOLL_K__ * sd_b) / close <= __UB_RATIO_MAX__
                      AND (amt_lb IS NULL OR amount >= __UB_AMT_MULT__ * amt_lb)
                 THEN 1 ELSE 0 END AS trig
      FROM mk
    ), en AS (
      -- 原 `(0.2 <= 0 OR breadth >= 0.2)` 的恒假项已删；市场宽度闸**是活的**
      SELECT *, CASE WHEN trig = 1
                      AND coalesce(lag(trig) OVER (PARTITION BY ts_code ORDER BY time), 0) = 0
                      AND breadth >= __UB_BREADTH_MIN__
                 THEN 1 ELSE 0 END AS entry,
               row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn,
               lead(open)     OVER (PARTITION BY ts_code ORDER BY time) AS next_open
      FROM sg
    ), st AS (
      SELECT *,
             max(CASE WHEN entry = 1 THEN rn   END) OVER wrun AS last_entry_rn,
             max(CASE WHEN entry = 1 THEN time END) OVER wrun AS last_entry_t
      FROM en
      WINDOW wrun AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
    ), px AS (
      SELECT s.*, e.next_open AS entry_px
      FROM st s LEFT JOIN en e ON e.ts_code = s.ts_code AND e.rn = s.last_entry_rn
    ), ex AS (
      -- 出口：① 回落到中轨 ② 满 N 根  ③ adverse 止损
      --（原 `0 = 1 AND … close <= hi_n*(1-0.08)` 的 8% 移动止盈项恒假 ⇒ 已删，连带 hi_n / wt 窗口）
      SELECT *,
             CASE WHEN last_entry_rn IS NOT NULL
                   AND rn > last_entry_rn
                   AND (   (ma_b IS NOT NULL AND close < ma_b)
                        OR ((rn - last_entry_rn) >= __UB_HOLD_BARS__)
                        OR (__UB_STOP__ > 0 AND entry_px IS NOT NULL AND close <= entry_px * (1 - __UB_STOP__)) )
                  THEN time END AS exit_t
      FROM px
    ), lst AS (
      SELECT *,
             max(exit_t) OVER wprev AS last_exit
      FROM ex
      WINDOW wprev AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING)
    ), kk AS (
      SELECT * FROM lst WHERE time >= TIMESTAMP '__TRADE_START__'
    )
    , ub_sel AS (
    SELECT ts_code, time,
           CASE WHEN last_entry_t IS NOT NULL
                 AND time >= last_entry_t
                 AND (last_exit IS NULL OR last_entry_t > last_exit)
                THEN 1 ELSE 0 END AS signal,
           (ma_b + __UB_BOLL_K__ * sd_b) / NULLIF(close, 0) AS prio,
           entry_px
    FROM kk
    )
    SELECT ts_code, time, signal, prio,
           -- 🔴 多头腿：止损在价格下方 ⇒ × (1 - stop)
           CASE WHEN signal = 1 AND entry_px IS NOT NULL AND entry_px > 0
                THEN entry_px * (1.0 - __UB_STOP__) END AS stop_px
    FROM ub_sel ORDER BY time, ts_code
    ),
    -- ── panic 持仓区间（pn_exit_own）：直接取递归 walk 的 kept.t0 / kept.t_exit ──
    --    ⚠️ 两个端点都已是**决策时刻**口径（见 plan2），跨层比较**不再**补 *_phase。
    panic_span AS (
      SELECT ts_code, time AS t0, t_exit FROM panic_s WHERE signal = 1
    ),
    -- ── 调度层 ①：合并成候选集（每腿每 bar 一行）──
    u AS (
    SELECT CAST(NULL AS VARCHAR) AS leg, ts_code, time, signal,
           CAST(__SH_FRAC__ AS DOUBLE) * liq_mult AS w_leg,
           CAST(-1000.0 + coalesce(prio, 0) AS DOUBLE) AS prio,
           CAST(__SH_LEV__ AS DOUBLE) AS leverage,
           CAST(sh_s.stop_px AS DOUBLE) AS stop_px
    -- 🔴 腿开关的**唯一**切点：关掉的腿在本分支输出 0 行 ⇒ 一行都不进 `u`（详见文件头「四腿独立开关」）
    FROM (SELECT ts_code, time + INTERVAL __SH_PHASE__ SECOND AS time, signal, prio, liq_mult, stop_px
          FROM sh_s WHERE __LEG_SH_ON__) sh_s
    UNION ALL
    SELECT CAST(NULL AS VARCHAR) AS leg, ts_code, time, signal,
           CAST(__LB_FRAC__ AS DOUBLE) AS w_leg,
           CAST(-100.0 + coalesce(prio, 0) AS DOUBLE) AS prio,
           CAST(__LB_LEV__ AS DOUBLE) AS leverage,
           -- 🔴 lb 腿**不给价位**：`lb_stop=0.99` 是**设计性拆除**（5x 下强平线 ≈ −17% 比 20%
           --    止损线更近 ⇒ 装回去也是装饰，见文件头 §「拆止损」）。要复活必须先改杠杆档再谈。
           CAST(NULL AS DOUBLE) AS stop_px
    FROM (SELECT ts_code, time, signal, prio
          FROM lb_s WHERE __LEG_LB_ON__) lb_s
    UNION ALL
    -- 🔴 变体2：**只有 panic 腿带 leg 标签**（sh/lb/ub 为 NULL）。
    --    理由：引擎「反向持仓 ⇒ 平掉」分支认 leg（leg + 无 close_frac = 平那条腿），
    --    给 sh/lb/ub 贴标签会把它们的反手平仓改成按腿平仓 ⇒ 拒单 + 权益路径位移。
    --    按腿减仓只需要 panic 一条腿有标签。
    SELECT 'panic' AS leg, ts_code, time, signal,
           CAST(__PN_FRAC__ AS DOUBLE) AS w_leg,
           CAST(0.0 + coalesce(prio, 0) AS DOUBLE) AS prio,
           CAST(__PN_LEV__ AS DOUBLE) AS leverage,
           CAST(panic_s.stop_px AS DOUBLE) AS stop_px
    -- ⚠️ panic 的 time 在 panic_s 内部就已是**决策时刻**（4h 档 = 桶末 / 15m 档 = 触发+15min）
    --    ⇒ 这里**不再**加 `pn_phase`（加了会让 15m 档的出场推迟到下一个 4h 边界）。
    FROM (SELECT ts_code, time, signal, prio, stop_px
          FROM panic_s WHERE __LEG_PN_ON__) panic_s
    UNION ALL
    SELECT CAST(NULL AS VARCHAR) AS leg, ts_code, time, signal,
           CAST(__UB_FRAC__ AS DOUBLE) AS w_leg,
           CAST(100.0 + coalesce(prio, 0) AS DOUBLE) AS prio,
           CAST(__UB_LEV__ AS DOUBLE) AS leverage,
           CAST(ub_s.stop_px AS DOUBLE) AS stop_px
    FROM (SELECT ts_code, time + INTERVAL __UB_PHASE__ SECOND AS time, signal, prio, stop_px
          FROM ub_s WHERE __LEG_UB_ON__) ub_s
    ), live_sig AS (
      SELECT * FROM u WHERE signal <> 0
    ), best AS (
      -- 同一个 (标的, bar) 只留一个：prio 越小越优先（与引擎一致）
      SELECT *, row_number() OVER (PARTITION BY ts_code, time ORDER BY prio ASC, leg) AS rn FROM live_sig
    ), out_rows AS (
      -- 🔴 **开仓腿一律用 `frac` + `leverage`**（老板 2026-11-02 裁决 A：投多少保证金 × 加几倍）：
      --   引擎侧 `保证金 = 权益 × frac`、`名义 = 保证金 × 杠杆` ⇒ 名义/权益 = 原 w_leg×缩放。
      --   两种写法名义完全等价（`frac = w_leg_eff / leverage`），但**说人话**只需一个乘号。
      -- ⚠️ 原先这里还挂着「波动率目标 / 回撤刹车」两个乘子（`0.0 > 0 AND …`），恒 1.0 且其
      --   `LEFT JOIN mkt_dd` **一条都不中**（b4 桶起点 vs 调度层桶末，错位 3h45m，NOTES §13.6①）
      --   ⇒ 已知失效的开关比没有更危险，整段（含 mkt_ret / mkt_dd）已删。要复活必须先修 JOIN 口径。
      --   现存的全局标定量 = `sched_expo_cal`（缺省 1.0 = 关闭，`w_leg * 1.0` 逐位恒等）。
      SELECT b.ts_code, b.time, b.signal,
             b.w_leg * __SCHED_EXPO_CAL__ AS frac,
             CAST(NULL AS DOUBLE) AS weight,
             b.prio, b.leverage, b.leg,
             b.stop_px
      FROM best b WHERE b.rn = 1
      UNION ALL
      -- ── 调度层 ②：本 bar 没有任何腿想法 ⇒ **目标权重 ≈ 0**（`weight` = 目标语义：清了就平；
      --    `frac` 是"开仓/加仓多少保证金"，**没有平仓语义** ⇒ 平仓这一路必须留 weight）──
      SELECT u.ts_code, u.time, 0 AS signal, CAST(NULL AS DOUBLE) AS frac,
             0.000001 AS weight, 9.0 AS prio, u.leverage,
             CAST(NULL AS VARCHAR) AS leg,
             CAST(NULL AS DOUBLE) AS stop_px
      FROM (SELECT DISTINCT ts_code, time, leverage FROM u) u
      WHERE NOT EXISTS (SELECT 1 FROM live_sig s WHERE s.ts_code = u.ts_code AND s.time = u.time)
        -- ★pn_exit_own：panic 正在持有的 (标的,bar) ⇒ **不写**兜底平仓标记。
        --   严格不等 ⇒ 开仓根与出场根都不豁免（出场语义不变）。
        AND NOT (__PN_EXIT_OWN__ AND EXISTS (
              SELECT 1 FROM panic_span p
              WHERE p.ts_code = u.ts_code
                AND u.time > p.t0 AND u.time < p.t_exit))
    )
    -- 两列都在、但**每行只填一列**（开仓 → frac；平仓 → weight）⇒ 满足"定仓只许一列"的策略层闸
    SELECT ts_code, time, CAST(signal AS INTEGER) AS signal, frac, weight, prio, leverage,
           leg, stop_px
    FROM out_rows ORDER BY time, ts_code
"""


_STOP_GRIDS = ("4h", "15m")


def _stop_grid(params):
    """`pn_stop_grid` 归一：只接受 "4h" / "15m"（拼错 ⇒ ValueError，不许静默当 4h）。"""
    value = params["pn_stop_grid"]
    if not isinstance(value, str) or value not in _STOP_GRIDS:
        raise ValueError(f"CONFIG.params['pn_stop_grid'] 只接受 {_STOP_GRIDS}，得到 {value!r}")
    return value


def _max_conc(params):
    """`pn_max_conc` 归一：必须是非负整数（0 = 不限）。`True/False` 不算（bool 是 int 子类）。"""
    value = params["pn_max_conc"]
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"CONFIG.params['pn_max_conc'] 只接受非负整数（0=不限），得到 {value!r}")
    return value


def _exit_own_flag(params):
    """`pn_exit_own` 归一成严格 bool（只接受 true/false 或 0/1）。"""
    value = params["pn_exit_own"]
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    raise ValueError(f"CONFIG.params['pn_exit_own'] 只接受 true/false（或 0/1），得到 {value!r}")


def _span_probe_sql(sql):
    """截出「调度层 ①」之前的 CTE 头（`panic_span` 在其内），拼一条极轻的区间自洽探针。"""
    head = sql.split(_SPAN_PROBE_MARK, 1)[0].rstrip().rstrip(",")
    if "panic_span AS" not in head:
        raise ValueError("panic_span 没有定义在调度层之前（模板结构变了）—— fail-closed")
    return head + """
    SELECT count(*) AS n_span,
           count(*) FILTER (WHERE t_exit IS NULL) AS n_null,
           count(*) FILTER (WHERE t_exit <= t0)   AS n_bad
    FROM panic_span"""


def _check_panic_span(ctx, sql):
    """`pn_exit_own=True` 的 fail-closed：panic 持仓区间必须**存在且自洽**。

    不写成"没有区间就退化成现状"：那样 B 等于没开、读数看着"跑通了"，正是要防的假绿。
    """
    df = ctx.sql(_span_probe_sql(sql))
    n_span = int(df["n_span"].iloc[0])
    n_null = int(df["n_null"].iloc[0])
    n_bad = int(df["n_bad"].iloc[0])
    if n_span <= 0:
        raise ValueError(
            "pn_exit_own=True 但 panic_span 为空：本区间没有任何 panic 持仓区间"
            "（panic 腿被关掉？区间太短？）—— fail-closed，拒绝退化成现状")
    if n_null or n_bad:
        raise ValueError(
            f"pn_exit_own=True 但 panic_span 不自洽：t_exit 缺失 {n_null} 条 / t_exit<=t0 {n_bad} 条")


_STOP_MODE_CODES = {"pct": 0, "atr": 1, "low": 2}


def _exit_mode_cfg(params):
    """把 panic 出口旋钮归一化，非法值一律 fail-closed（绝不静默退回缺省）。

    * `pn_stop_mode` 只接受 "pct"/"atr"/"low"（首尾空白与大小写宽容）；
    * `pn_tp_pct` / `pn_tp_rr` 须 >= 0；**两者同时 > 0 ⇒ ValueError**（否则总有一个是装饰性参数）；
    * `pn_stop_atr_mult` > 0；`pn_stop_atr_win` / `pn_stop_low_win` > 1。
    """
    mode = params["pn_stop_mode"]
    if not isinstance(mode, str) or mode.strip().lower() not in _STOP_MODE_CODES:
        raise ValueError(f"CONFIG.params['pn_stop_mode'] 只接受 'pct'/'atr'/'low'，得到 {mode!r}"
                         "（拼错不许静默退回固定百分比止损）")
    code = _STOP_MODE_CODES[mode.strip().lower()]
    try:
        tp_pct = float(params["pn_tp_pct"])
        tp_rr = float(params["pn_tp_rr"])
    except (TypeError, ValueError):
        raise ValueError("CONFIG.params['pn_tp_pct'/'pn_tp_rr'] 须为数值") from None
    if tp_pct < 0 or tp_rr < 0:
        raise ValueError(f"pn_tp_pct={tp_pct} / pn_tp_rr={tp_rr} 须 >= 0")
    if tp_pct > 0 and tp_rr > 0:
        raise ValueError(f"CONFIG.params['pn_tp_pct']={tp_pct} 与 'pn_tp_rr'={tp_rr} 互斥："
                         "两条止盈线同时开着只能静默择一 ⇒ 其中一个会变成装饰性参数")
    if code == 1 and float(params["pn_stop_atr_mult"]) <= 0:
        raise ValueError(f"CONFIG.params['pn_stop_atr_mult'] 须 > 0，得到 {params['pn_stop_atr_mult']!r}")
    for key in ("pn_stop_atr_win", "pn_stop_low_win"):
        if int(params[key]) <= 1:
            raise ValueError(f"CONFIG.params[{key!r}] 须 > 1，得到 {params[key]!r}")
    return {"mode_code": code, "tp_pct": tp_pct, "tp_rr": tp_rr}


def signals(ctx):
    """出信号：腿开关 + panic 旋钮校验 + SQL 模板 + CONFIG.params 注参（无 import / 无 IO）。"""
    params = dict(CONFIG["params"])
    flags = _leg_flags(params)              # 归一成严格 bool，并拦「四腿全关」
    params.update(flags)
    params["pn_exit_own"] = _exit_own_flag(params)
    params["pn_max_conc"] = _max_conc(params)
    grid = _stop_grid(params)
    params["pn_stop_15m"] = (grid == "15m")     # 派生布尔：模板里用 __PN_STOP_15M__
    ecfg = _exit_mode_cfg(params)
    params["pn_stop_mode_code"] = ecfg["mode_code"]
    sql = _render(SQL_TEMPLATE, params)

    # 🔴 非缺省出口（动态止损 / 止盈）⇒ 整段替换 plan0..plan2；替换前断言旧段存在（防装饰性参数）
    ext_on = ecfg["mode_code"] != 0 or ecfg["tp_pct"] > 0 or ecfg["tp_rr"] > 0
    if ext_on:
        block = _PLAN_EXT_15M if grid == "15m" else _PLAN_EXT_4H
        old = _render(_PLAN_ORIG, params)
        if old not in sql:
            raise ValueError("缺省 plan 段在 SQL 里找不到 ⇒ 扩展档替换失败（模板结构变了），fail-closed")
        sql = sql.replace(old, _render(block, params), 1)

    # 🔴 延迟入场：把 panic 腿的**决策时刻**整体后移 N×15min（引擎 next_open ⇒ 实际成交晚 N 根）。
    #    只平移 leg='panic' 的行；其它腿逐字节不变。缺省 0 ⇒ 不包一层、SQL 与原载体完全相同。
    _delay = int(params.get("pn_delay_bars", 0) or 0)
    if _delay > 0:
        sql = ("SELECT * REPLACE (CASE WHEN leg = 'panic' THEN time + INTERVAL '%d minutes' "
               "ELSE time END AS time) FROM (\n%s\n) AS _delay_q" % (_delay * 15, sql))

    if params["pn_exit_own"]:
        if not flags["leg_pn_on"]:
            raise ValueError("pn_exit_own=True 要求 leg_pn_on=True"
                             "（panic 腿关掉就没有持仓区间可豁免）— fail-closed")
        _check_panic_span(ctx, sql)
    return ctx.sql_signal(sql)


# ══════════════════════════════════════════════════════════════════════════════
# 【工作区载体专有】精确版 panic 梯度减仓 manage()（腿账本 DEF-20261108-03 + 时点正本 DEF-20261108-02）
# ══════════════════════════════════════════════════════════════════════════════
# 规则（老板 2026-11-08 原话）：
#   ① bar5 收盘（决策戳 t_fill+75min）⇒ panic 腿减 pn_cut_frac（缺省 1/4）
#   ② bar12 收盘（决策戳 t_fill+180min）且 close(bar12) < 入场价 P0 ⇒ panic 腿全平
#   ③ 到期出场 t_fill+225min ⇒ **原版信号层不动**（本 manage 不参与）
#   ④ 原版 20% 止损 ⇒ **不动**（信号层 scan15）
#
# 🔴 为什么"按腿"而不是"按净持仓"：同一标的上可能同时有 lb/ub/sh 的份额，
#    按净持仓减 25% 会连带削掉别的腿（11-08 近似版实测 17.5% 的笔受影响）。
#    ctx.reduce(sym, f, leg="panic") ⇒ 引擎取 legs.size_of(sym, "panic") × f。
#
# 🔴 分母口径（实测，见报告 §3）：605 笔 panic 事件里**同标的并发 = 0 笔**
#    （panic 是 0/1 边沿状态机，同一标的上一笔没平就不会有下一笔）
#    ⇒ panic 腿份额 ≡ 本事件切片 ⇒ f = 切片×25% / 腿份额 = 0.25（逐位）。
#
# 🔴 事件表从**参考态成交**恢复（ctx.trades()）。两遍管线的参考态：
#    --crypto-anchor prev ⇒ 第 1 轮是幻想试跑（0 行，见下 defer），此后是上一轮真实态。
#
# 🔴 实现约束（受限命名空间，实测踩过）：**不许 import / 不许 open / 不许 strftime**
#    （Timestamp.strftime 内部要 __import__ ⇒ KeyError；改用 numpy datetime64 + 字符串切片）。
_PN_LEG = "panic"
_BAR_MIN = 15                      # 执行栅格（crypto:15m）
_TFMT = "%Y-%m-%d %H:%M:%S"
_NOTE_CUT = "精确梯度：bar5 减仓（按腿 panic）"
_NOTE_CUT12 = "精确梯度：bar12 仍亏 ⇒ 平 panic 腿"


def _flag_on(value, key):
    """布尔旋钮归一（true/false 或 0/1）；其它值 fail-closed（不许静默当"关"）。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    raise ValueError("CONFIG.params[%r] 只接受 true/false（或 0/1），得到 %r" % (key, value))


def _np_dt(strs):
    """'YYYY-MM-DD HH:MM:SS' 字符串数组 → numpy datetime64[s]（不用 pandas，避开 lazy import）。"""
    return np.array([str(s) for s in strs], dtype="datetime64[s]")


def _np_str(arr):
    """datetime64[s] 数组 → 'YYYY-MM-DD HH:MM:SS' 字符串列表（不用 strftime）。"""
    return [s.replace("T", " ") for s in np.datetime_as_string(arr, unit="s").tolist()]


def _bars_index(ctx, need_by_sym):
    """按标的取 (ts_code, t) -> (open, close)；只扫需要的标的与时刻（不做全表笛卡尔）。"""
    b = ctx.bars()
    if b is None or len(b) == 0:
        return {}
    idx = {}
    tcol = b["t"]
    sc = b["ts_code"]
    for sym in need_by_sym:
        ts = need_by_sym[sym]
        sub = b.loc[(sc == sym) & tcol.isin(ts)]
        if len(sub) == 0:
            continue
        for t, o, c in zip(sub["t"].tolist(), sub["open"].tolist(), sub["close"].tolist()):
            idx[(sym, str(t))] = (o, c)
    return idx


def _build_schedule(ctx, params):
    """从参考态成交恢复 panic 事件表 ⇒ {决策时刻: [(kind, symbol, P0, close12), ...]}。

    只算一次，缓存在 ctx.st（跨事件持久）。参考态整表为空 ⇒ 返回 None（本轮推迟）。
    """
    st = ctx.st
    if st.get("_precise_sched") is not None:
        return st["_precise_sched"]
    tr = ctx.trades()
    # 🔴 参考态**可能整表为空**：--crypto-anchor prev 的第 1 轮锚点仍是幻想试跑
    #    （capital=1e9 / size_fraction=1e-4），r5c 的 panic 名义 1.5e8 会被逐符号杠杆档位
    #    拒光 ⇒ trades 0 行（实测，见报告 §2）。这不是错误，是"还没有真实态可看"
    #    ⇒ **推迟**（本轮不出决策），下一轮 prev 锚点就有真实成交了。
    #    ⚠️ 静默降级的防线不在这里，在**产物级断言**：交付脚本必须核
    #    「decisions_final 里的 bar5 减仓行数 == panic 开仓行数」，不等即判红。
    if tr is None or len(tr) == 0:
        st["_precise_deferred"] = True
        return None
    if "leg" not in tr.columns:
        # 🔴 2026 单窗口实测（2026-11-08）：幻想试跑在 10 个月窗口里只成交 1 笔（ETHUSDT 非 panic）
        #    ⇒ 状态表的 leg 列被整列省略。这与「整表为空」同义（该锚点里没有任何带腿的成交），
        #    不是错误 ⇒ **同样推迟**（本轮不出决策），下一轮 prev 锚点就有真实带腿成交了。
        #    静默降级的防线仍在产物级断言：交付脚本核「bar5 减仓行数 == panic 开仓行数」。
        st["_precise_deferred"] = True
        return None
    if "symbol" not in tr.columns:
        raise ValueError("精确梯度减仓：参考态成交缺 symbol 列 —— fail-closed")
    legs = tr["leg"].tolist()
    acts = tr["action"].tolist()
    syms = tr["symbol"].tolist()
    tstr = tr["time"].tolist()
    ev_sym = []
    ev_t = []
    seen = set()
    for i in range(len(legs)):
        if legs[i] != _PN_LEG:
            continue
        if acts[i] not in ("open", "increase"):
            continue
        sym = str(syms[i])
        t0 = str(tstr[i])
        key = (sym, t0)
        if key in seen:            # 同 (标的, 成交时刻) 只算一笔事件
            continue
        seen.add(key)
        ev_sym.append(sym)
        ev_t.append(t0)
    if not ev_sym:
        # 🔴 2026-11-08 滚动窗口实测：短窗口（6 个月）里**幻想试跑锚点可能一笔 panic 都没有**
        #    （1e9 资金 + 逐符号杠杆档位把 panic 名义拒光）⇒ 这与"整表为空/无 leg 列"同义：
        #    该锚点没有 panic 事件可排期 ⇒ **推迟**（本轮不出决策），下一轮 prev 锚点就有真实成交。
        #    ⚠️ 真·配置错误（leg_pn_on 关掉）另有防线：那会让参考态**整表没有 panic 行**，
        #    而本分支只在"有行但无 panic"时触发；交付侧仍核「bar12 行数 == 盈利 panic 回合数」。
        st["_precise_deferred"] = True
        return None
    b5 = int(params["pn_cut_bar5"])
    b12 = int(params["pn_cut_bar12"])
    if b5 <= 0 or b12 <= b5:
        raise ValueError("CONFIG.params 的 pn_cut_bar5/pn_cut_bar12 须 0 < bar5 < bar12，"
                         "得到 %r/%r" % (b5, b12))
    t0a = _np_dt(ev_t)
    s_fill = _np_str(t0a)
    s_cut = _np_str(t0a + np.timedelta64(_BAR_MIN * b5, "m"))
    s_c12 = _np_str(t0a + np.timedelta64(_BAR_MIN * b12, "m"))
    need_by_sym = {}
    for i in range(len(ev_sym)):
        need_by_sym.setdefault(ev_sym[i], set()).update((s_fill[i], s_c12[i]))
    idx = _bars_index(ctx, need_by_sym)

    sched = {}
    n_nobar0 = 0
    n_nobar12 = 0
    for i in range(len(ev_sym)):
        sym = ev_sym[i]
        bar0 = idx.get((sym, s_fill[i]))
        bar12 = idx.get((sym, s_c12[i]))
        if bar0 is None:
            n_nobar0 += 1
        if bar12 is None:
            n_nobar12 += 1
        p0 = None if bar0 is None else float(bar0[0])
        c12 = None if bar12 is None else float(bar12[1])
        sched.setdefault(s_cut[i], []).append(("cut", sym, p0, None))
        sched.setdefault(s_c12[i], []).append(("cut12", sym, p0, c12))
    st["_precise_sched"] = sched
    st["_precise_n"] = {"events": len(ev_sym), "nobar0": n_nobar0, "nobar12": n_nobar12,
                        "sched_slots": len(sched)}
    return sched


def manage(ctx):
    """逐事件（= 参考态持仓时刻 ∪ 交易日）驱动：只在 bar5 / bar12 两个决策戳动手。"""
    params = CONFIG["params"]
    if not _flag_on(params["precise_on"], "precise_on"):
        return
    sched = _build_schedule(ctx, params)
    if sched is None:            # 参考态还没有真实成交（第 1 轮 prev 锚点）⇒ 本轮推迟
        return
    today = str(ctx.today)
    acts = sched.get(today)
    if not acts:
        return
    frac = float(params["pn_cut_frac"])
    if not (0.0 < frac <= 1.0):
        raise ValueError("CONFIG.params['pn_cut_frac'] 须在 (0,1]，得到 %r" % (frac,))
    _cut5 = _flag_on(params.get("cut5_on", False), "cut5_on")
    _cut12 = _flag_on(params.get("cut12_on", False), "cut12_on")
    for kind, sym, p0, c12 in acts:
        if ctx.pos(sym) is None:          # 参考态里没有该标的 ⇒ 不发（不静默改语义）
            continue
        if kind == "cut":
            if not _cut5:                 # 消融：bar5 关 ⇒ 不发
                continue
            ctx.reduce(sym, frac, leg=_PN_LEG, reason=_NOTE_CUT)
            continue
        if not _cut12:                    # 消融：bar12 关 ⇒ 不发
            continue
        # bar12：只在"仍亏"（收盘价 < 入场价 P0）时平；取不到价 ⇒ 不平（报告里登记）
        if c12 is None or p0 is None:
            continue
        if c12 < p0:
            ctx.close(sym, reason=_NOTE_CUT12, leg=_PN_LEG)
