# -*- coding: utf-8 -*-
r"""crypto_magic_r5c.py —— Magic R5 **c 版 · 实验基线**（老板 2026-11-07「固化 AB 版本，注册成 MagicR5c」）

# ═══════════════════════════════════════════════════════════════════════════════
# 🔴 一句话定位：**这是"实验基线"，不是"已验证的改进版"。**
#    与 `crypto_magic_r5` 的关系是**并列的另一个实验版本**，不是替代、不是升级、不是"改进"。
#    采纳与否由老板按 NOTES.md 的读数与下面这段验证状态决定。
# ═══════════════════════════════════════════════════════════════════════════════

## AB 三条件（本文件的缺省参数）

| 条件 | 旋钮 | 缺省 | 语义 |
|:--|:--|:--|:--|
| ① 只持有 1 根 | `pn_hold_bars` | **1** | panic 事件最长持有 1 根 4h；出场决策时刻 = `t0 + 4h + pn_phase`，引擎 `next_open` ⇒ 下一根 15m 开盘成交 |
| ② 固定 20% 止损 | `pn_stop_mode="pct"` + `pn_stop` | **pct / 0.20** | 止损距离恒为入场价的 20%（**不含**前低止损 `stop_mode="low"`） |
| ③ 15 分钟判定 | `pn_stop_grid` | **"15m"** | 逐 15m 收盘判：开仓后 16 根 15m 内第一个 `close <= 入场×0.80` 的 15m 触发，出厂 = 触发 15m + 15min |

其余三腿（sh / lb / ub）与调度层（跨腿 prio、兜底平仓、`weight`/`frac` 协议）**与 `crypto_magic_r5.py` 逐字相同**。
4% 止盈**关**（`pn_tp_pct=0.0`）；前低/ATR 止损与止盈旋钮**保留但缺省不启用**（供实验覆盖）。

## 🔴 验证状态（REQ-20261107-17 · 10 个窗口 × 2 版 × 2 套预热口径 = 40 个 run）

**结论：判「噪声 / 过拟合」。** 五条实证：

1. **OOS Δ 转负**：OOS 段（20250701–20261030）AB 比现状 G0 少赚 **−17.73pp（134 天前伸口径）/ −15.19pp（400 天口径）** ——
   两套口径都负。按跑前写死的判定规则（≥60% 窗口胜 + Δ 中位为正 + **OOS Δ 为正**），第 ③ 条不满足 ⇒ 噪声。
2. **机制占比为负**：全窗机制贡献占比 **−3.2%（134 天）/ −16.1%（400 天）** ⇒
   全窗 **+852.62pp**（3995.15% vs 3142.54%）几乎全部来自**权益路径连锁**，不是机制本身变好。
3. **增益的腿归属**：全窗 +852pp 里 **lb 占 71%（+309,558）、ub 占 18%（+76,678）、panic 自己只占 11%（+40,705）** ——
   改的是 panic 的出场，最大受益者却是 lb。
4. **OOS 段 panic 自己亏**：OOS 段 panic 逐腿 **−19,960**，而 lb/ub 的溢出只有 **+5,054** ⇒ 合计 −14,906 ⇒ **OOS 净负**。
5. **机制指纹**：AB 与 G0 的「<2h 极短持仓段」在全部 10 个窗口、两套口径下**都是 0** ——
   说明它不是靠"像前低止损那样砍在错位置"来产生差异；差异来自"持仓略短 ⇒ 资金周转加快 ⇒ 复利放大"。

**逐窗口 Δ（134 天口径，与历史基线可比）**：
W_FULL **+852.62pp** ✅ ｜ W2024 +71.86 ✅ ｜ W2025 +29.14 ✅ ｜ W2026 **−5.90** ❌ ｜
IS +226.15 ✅ ｜ **OOS −17.73** ❌ ｜ R1 +27.37 ✅ ｜ R2 +8.37 ✅ ｜ R3 −0.19 ❌ ｜ R4 **−4.68** ❌
（胜率 6/10 = 60.0%，Δ 中位 +17.87pp；正 Δ 集中在 2024–2025 与早段滚动窗，**2026 起转负**。）

## 三条合格线（全窗 20240201–20261030 · 134 天前伸口径）

夏普 **2.8369 ✅（≥1.00）** ｜ MDD **−18.73% ✅（不差于 −20.41%）** ｜ β中性 α **+145.09% 对同池 / +144.64% 对 BTC ✅（≥+12.57%）**
⇒ **三条线本身都过**；被判噪声的原因是**OOS 不成立**（见上），不是三条线不过。**这两件事必须分开说。**

## 与 `crypto_magic_r5.py` 的装配差别

**无装配差别**（2026-11-08 起）：`bars_start` 也在 `CONFIG` 顶层（值 `20230920`），与 r5 同形。

> 2026-11-07 曾把它放进 `CONFIG["params"]`（想让 `--params` 能覆盖 —— 滚动/OOS 实验要）；
> **11-08 挪回顶层**：门禁「策略层测试」的结构判据（`apps/strategy/tests/test_magic_bars_start.py`，
> 即 r5 2026-11-04 漏项根因的回归）只认 `CONFIG` **顶层**键 ⇒ params-only 被判
> 「CONFIG.bars_start 缺失/空」（本轮门禁红的直接原因）。
> 🔴 两者对**实际装载窗口等价**：`sources.materialize_bars_crypto` 读的是
> `_cfg.get("bars_start") or _prm.get("bars_start")`，值同为 `20230920`；实测对拍 =
> `工作区\门禁两红_20261108\A_改前.json` ↔ `A_改后.json`（bars 行数 27,648 / 起点 2023-09-20 /
> sha256 **逐位相同**）。缺失对照组（两边都删）会变成 2023-09-21 08:00 ⇒ 该对拍**能变红**。
> ⚠️ **代价（如实登记，不是"顺手更优"）**：顶层优先 ⇒ `--params '{"bars_start":…}'` **不再生效**，
> 该键已从 `params` 删除（再用会 `bad_args` 报"未声明参数"，**不会**静默失效）；
> 滚动/OOS 实验要换起点，请复制载体文件改本行（11-07 的实验载体本来就是这么做的）。

其余 `bars_warmup_bars=12800` / `trade_start` / `*_phase` / `grid_hours` / universe / 成本口径 / 保证金闸 **逐字相同**。

以下为 `crypto_magic_r5.py` 的原始说明（保留，供对照策略逻辑）。

crypto_magic_r5.py —— Magic R5（**版本B = 四腿全部 3x**）· 正式注册策略文件。

> 注册依据：老板 2026-11-03 批准「选 B（3x，推荐）」；母任务 `REQ-20261103-10`。
> 口径正本 = `报告\\回测\\crypto_magic_r5\\NOTES.md`（逐腿依据 / 三线读数 / 成本 ±50% / 逐年 /
> 9 笔强平明细 / 三条已知局限 + panic·ub 未归一）。**改本文件前先读那份 NOTES。**
> 锚点 run（唯一读数真源）= `报告\\回测\\crypto_magic_r5\\20261104_112334_20240201-20261030_full`
> ⇒ 本文件必须能**逐位复现**该 run：+3142.54% / 夏普 2.7405（verdict 日口径，bar 口径 2.5720）/
> MDD −19.5691% / β中性α（同池）+138.72% / 成交 2207 / 拒单 554 / 保证金闸拒单 0 /
> 保证金峰值 76.56% / 强平 9 笔 −348,060。
> 🔴 2026-11-07 **A 类重构**后文件 sha256 变了，锚点 run 的 sha 对不上是**预期**；
> 「锚点 run ↔ 本文件」的对应关系由**读数逐位复现 + `verify repro` PASS** 建立，见 NOTES §14。

## 出处（🔴 本文件**不是** `compose.py` 的产物）

结构来自 `crypto_magic_r4b.py`（compose 产物：四腿组合）**加**调度层四腿杠杆参数化
（`sh_lev`/`lb_lev`/`pn_lev`/`ub_lev`，研发期载体 = `工作区\\MagicR5研发_20261103\\候选\\候选I_全腿杠杆可调.py`），
再把版本B 的 frac / 杠杆**烘焙成本文件的 CONFIG 缺省值**（不再需要 `--params`）。
**四条腿的 SQL 语义仍逐字取自候选**；2026-11-07 A 类重构只做了「等价直白化 + 参数化」，
没有改任何判定逻辑（读数逐位复现，证据见 NOTES §14）。

## 腿间资金配置（版本B；保证金 frac = 每个持仓的保证金/权益；杠杆 = 交易所整数杠杆；名义 = frac × 杠杆）

| 腿 | 语义 | 保证金 frac | 杠杆 | 每笔名义 | 依据 |
|:--|:--|--:|:--:|--:|:--|
| sh    | 下跌后反弹做空（bear-rally-fade） | 6.18485%   | 3x | 18.5546% | 风险归一 `frac = (20.41% ÷ 5.5) ÷ (20% × 3)` |
| lb    | 布林下轨回归做多 | 6.18485%   | 3x | 18.5546% | 同上（连亏笔数 5→**5.5**：3x 实测最坏连亏 > 5 笔） |
| panic | 恐慌反转做多 | 5.00000%   | 3x | 15.0000% | **原值 0.15 ÷ 3**（1x→3x 后名义不变） |
| ub    | 布林上轨回归做多 | 3.33333%   | 3x | 10.0000% | **原值 0.10 ÷ 3**（`0.0333333333` = 0.10÷3） |
| **合计** | — | **20.703%** | — | **62.1091%** | 同腿可多仓 ⇒ 实际占用会叠加，看产物 `crypto.book.margin_peak` |

⚠️ 合计名义 **62.11% < 版本A 的 65.8%**：sh/lb 被风险归一后名义
**30% / 15%（R4b 原档）→ 20.4% / 20.4%（版本A：0.102 × 2x）→ 18.55% / 18.55%（版本B：0.0618485 × 3x）**，
panic/ub 名义不变（15% / 10%）。**归一不是降风险，是把"每笔风险"换成"连亏 5.5 笔不破产"的尺度。**

> ⚠️ **这里的"名义不变"= 杠杆归一（特定需求），不是研究探索的默认框架**（老板 2026-11-04 定）：
> 它回答的是"同一策略从 1x 提到 3x 时，为了让读数与 1x 版可比、且每笔风险尺度不变 ⇒ 把 frac 除以 3"，
> 属**结构性理由**（可比的同名义对照）。**禁止**把它推广成"研发时先假定名义不变再调杠杆" ——
> 探索的默认顺序是**保证金 → 杠杆 → 名义**（正本 = `.agents/docs/策略研发方法论.md` §4.5）。

## 架构（老板 2026-11-01 定的分工）

* **信号层** = 四条腿（各自独立策略文件的 SQL，已逐字内联）：决定"买什么"（方向 + 腿内优先级）。
  ⚠️ 2026-11-07 起**腿内不再输出任何仓位列**（`weight`/`leverage`/`frac`）：调度层从来没读过它们
  （见 NOTES §12「死列」），留在文件里等于"写了不生效"。定仓**只有调度层一处**。
* **调度层** = 本文件 `u / best / out_rows` 三段：决定"何时买/买多少"（跨腿优先级 `prio` 升序 = 优先、
  每个 bar 每个标的最多一个目标、没有腿持仓时显式写 `weight=0.000001` 当平仓标记）。
  **开仓一律 `frac` + `leverage`**（保证金 = 权益×frac，名义 = 保证金×杠杆）；平仓只能走 `weight` 目标语义。
* **栅格 = 4h**（`crypto:4h` 口径）：信号由 15m bar **精确重采样**成 4h bar（`b4`，OHLCV 逐位相同），
  信号时间戳再对齐到 **4h 桶末（+13500s）**；`bars="crypto:15m"` 只是**执行/盯市栅格**，
  不是信号栅格 —— 两者别混（强平在 15m 极值上判，这是 9 笔强平的成因，见 NOTES §局限 2）。

## 🔧 四腿独立开关（2026-11-07 加；`REQ-20261107-03` 延续轮）

老板原话：「我可以通过一个很方便的方式传个参数，或者类似的方式，把目前策略中服役的四条腿中的一条或者几条关掉，
单独跑几条腿。」⇒ 四个布尔旋钮，**缺省全开 = 现状（零行为变更）**：

| 旋钮 | 关掉谁 | `--params` 写法 |
|:--|:--|:--|
| `leg_sh_on` | sh（下跌后反弹做空） | `--params '{"leg_sh_on":false}'` |
| `leg_lb_on` | lb（布林下轨回归做多） | `--params '{"leg_lb_on":false}'` |
| `leg_pn_on` | panic（恐慌反转做多） | `--params '{"leg_pn_on":false}'` |
| `leg_ub_on` | ub（布林上轨回归做多） | `--params '{"leg_ub_on":false}'` |

多个一起关就写在同一个 JSON 里（例：只留 panic = `--params '{"leg_sh_on":false,"leg_lb_on":false,"leg_ub_on":false}'`）。

🔴 **切点在哪、为什么只能在这里**：开关**只**作用在 `u` 的四个 `UNION ALL` 分支上
（每支的 `FROM (… FROM <腿>_s WHERE __LEG_*_ON__)`）——关掉的腿**一行都不进 `u`**。

**不允许**用 `signal=0` / `frac=0` / 保留行但权重 0 来实现，原因（实测机制，NOTES §13.6②/§14.4）：
调度层对「本 bar 没有任何腿胜出」的 `(标的, bar)` 会写 `weight=0.000001` 平仓标记，
而这个 `NOT EXISTS` 的**输入恰恰是 `u` 的 `(标的, bar)` 全集**。一条"留在 `u` 里但被关掉"的腿，
会替**所有标的每个 bar** 生成平仓标记 ⇒ 把**其他腿的持仓全平掉**。
同理，这条腿的 `(标的, bar)` 全集还会撑大 `u` 的维度，改动平仓标记的覆盖面。

⚠️ 两个口径后果（别当成 bug）：
1. **关腿只省一点算力**：被关腿的 CTE 仍写在 SQL 里（`WHERE FALSE`），但 DuckDB 会剪掉它 ——
   实测 `metrics.signal_seconds`：全开 2.573 s → 关 sh 2.524 s → 关 sh+lb 1.758 s → 只留 panic 0.720 s。
   但信号只占端到端 ~3%（≈79~95 s 里 2.6 s）⇒ **端到端时间基本不变，别指望用开关加速回测**。
2. **腿间调度竞争会变**：槽位（`max_positions=10`）、保证金、跨腿 `prio` 排序都随开腿数变化 ⇒
   **单腿跑 ≠ 组合里该腿的贡献**，详见 `工作区\\MagicR5腿开关_20261107\\腿开关报告.md`。

🔴 **四腿全关 = fail-closed**：`signals()` 先过 `_leg_flags()`，四条全 `false` 直接 `ValueError`
（runner 包成 `BadArgs` ⇒ CLI rc=2），**不许**当成空策略静默跑出空决策。

## 🔴 自包含（老板 2026-11-02 硬约束）

本文件**运行期零依赖**：不 import、不读文件、不用 `__file__`；四条腿的 SQL 已逐字内联。
部署只传这一个 `.py`（`远端实盘.py deploy-strategy`）。判据 = 门禁「策略契约」域 ④。

## 账户级闸（版本B 口径 —— 只有一道，且当前不触发）

* `max_margin_ratio = 1.00`（Σ保证金/权益）：**声明**，作为**制度兜底**；
  但版本B 保证金占用峰值只有 **76.56%** ⇒ **当前配置下一次都不触发（闸拒单 0）**。
  🔴 **别以为它提供了账户级保护** —— 这一点必须随读数一起交付（NOTES §局限 1）。
* `max_gross_ratio`：**不声明**（老板 2026-11-02 令：敞口闸 10.0 + **不拦单**）。
  实测敞口峰值 **2.2453** < 10.0 ⇒ 即便声明也不会触发。

## 🔧 2026-11-07 A 类重构（等价直白化 + 迭代旋钮；母任务 REQ-20261107-03）

**硬定义**：文件 sha256 变了，但锚点 run 的 7 项读数**逐位相同**（+ `verify repro` PASS）。
下面每一项都属"等价改写"，**不是**行为改动；证据见 `工作区\\MagicR5重构_20261107\\重构报告.md`。

1. **参数一处真源**：所有可调点进 `CONFIG["params"]`，SQL 模板用 `__TAG__` 占位、`_render()` 统一注参
   （不再散落 13 处手工 `sql.replace`）。SQL 里的 `TIMESTAMP '2024-02-01'` 与
   `CONFIG.params.trade_start` 从此**不是两处真源**。
   🔴 **缺省值一律等于重构前的硬编码字面量** ⇒ 不带 `--params` 时行为与 11-04 定稿逐位一致。
   `_render()` 末尾**留残留占位符即 `ValueError`**（fail-closed，防拼错标签静默失效）。
2. **清掉 compose 残留的恒真/恒假分支**（含原表达式，便于审计）：
   | 原写法 | 新写法 | 为什么等价 |
   |:--|:--|:--|
   | `CASE WHEN 0 > 0 AND c.rn IS NOT NULL THEN 0.1*least(greatest(atr_base/atr20,.6),1.666…) ELSE 0.1 END AS frac` | **删**（该腿不再输出 `frac`） | 恒假 ⇒ 永远走 `ELSE 0.1`；且该列被调度层 `__SH_FRAC__` 覆盖（死列） |
   | `CASE WHEN 2.0 > 1.0 AND g.qv20 >= 2e8 THEN 2.0 ELSE 1.0 END AS leverage` | 提为 `sh_liq_mult`/`sh_liq_qv_th` 旋钮，**缺省 1.0 = 关**，折进调度层 `w_leg`（保证金 frac） | 原列被调度层 `__SH_LEV__` 覆盖（死列）；原设计值 2.0 / R5 候选 1.5 作为旋钮取值留档。**不能乘杠杆**：杠杆必须正整数，×1.5 ⇒ 4.5x ⇒ `bad_args`（实测） |
   | `WHERE day_rank <= 999999`（+ `row_number() … AS day_rank`） | **删**（整列无人读） | `day_rank` 是 `row_number()`，恒 ≥1 且 ≤ 总行数 ⇒ 恒真 |
   | `(0.0 > 0 AND close >= entry_px*(1.0+0.0*coalesce(entry_atr,0.0)))` | **删** | 恒假 ⇒ 该 OR 项从不成立；`entry_atr` 随之成死列 |
   | `(0.09 > 0 AND …)` / `(0.0 <= 0 AND 0.2 > 0 AND …)` | 去掉恒真前缀，只留条件本体 | `TRUE AND X ≡ X` |
   | `CASE WHEN 0.0 > 0 AND v.vol … END * CASE WHEN 0.0 > 0 AND v.pdd … END`（+ `mkt_ret`/`mkt_dd`/LEFT JOIN） | **整段删** | 两个乘子恒 1.0 ⇒ `w_leg*1.0*1.0 ≡ w_leg`；且该挂点**已知失效**（JOIN 时间戳错位 3h45m，NOTES §13.6①）⇒ 留"打开也不生效"的开关比没有更危险 |
   | `AND volr >= 0.0` | `AND volr IS NOT NULL` | `volr = vol/avg(vol)`，分子分母均非负 ⇒ 非 NULL 时恒 ≥0；原写法真正过滤的是 NULL（0/0 / 空分母） |
   | `WHERE signal = 0 OR ord <= 10` | 同结构，`10` → `pn_rank_cap` 旋钮 | 结构未变，只是把上限提成参数 |
   | `rn > last_entry_rn + 1 - 1` | `rn > last_entry_rn` | 整数 `+1-1` 恒等 |
   | `(1 = 1 AND …)` / `(0 = 1 AND … close <= hi_n*(1-0.08))` | 前者去前缀；后者**删**（连带 `hi_n` 与 `wt` 窗口） | `TRUE AND X ≡ X`；`FALSE AND X ≡ FALSE` |
   | `(3.0 <= 0 OR amt_lb IS NULL OR amount >= 3.0*amt_lb)` | `(amt_lb IS NULL OR amount >= __UB_AMT_MULT__ * amt_lb)` | `FALSE OR X ≡ X`（该流动性闸**本来是活的**，别误以为它关着） |
   | `(0.2 <= 0 OR breadth >= 0.2)` | `breadth >= __UB_BREADTH_MIN__` | `FALSE OR X ≡ X`（**市场宽度闸也是活的**） |
   | 四腿尾部 `0.25/0.1/2.0 AS weight`、`… AS leverage`、panic 的 `0.06*LEAST(2.0,GREATEST(0.5,0.04/sig))` | **删** | 调度层一律自算 `frac`/`leverage`，这些腿内列从未被读取（NOTES §12） |
3. **旋钮**：腿内硬编码常量（阈值/窗口/倍数/名次上限/流动性门槛）全部进 `CONFIG["params"]`；
   昨天 15 轮调度层实验用到的开关（相位 `*_phase`、阈值 `pn_r1_th`、校准 `sched_expo_cal`、
   流动性分档 `sh_liq_mult`）都已做成旋钮，**缺省 = 关/等价现状**。
   旋钮台账（名字/语义/缺省值/原硬编码位置/是否通电验证）→ 重构报告 §2。
4. 🔴 **没做的事**（如实登记，别当已做）：
   * `volr >= 0.0` 之外**没有**任何"顺手修 bug"：`mkt_ret/mkt_dd` 的时间戳错位是**删除**而非修复；
     若将来要恢复波动率目标/回撤刹车，必须先修 JOIN 口径再按 NOTES §12 重建，**不能只把开关打开**。
   * `sig`（60 根 `r1` 波动）在逆 σ 定仓被删后**已无消费者**，但删它要动递归 `walk` 链 ⇒ **保留为诊断量**。
   * `pn_hold_bars` 只改"最长持有根数"，止损扫描深度仍是硬编码的 3 根（改它必须同步那 3 个 CASE）。
"""

CONFIG = {
    "name": "crypto_magic_r5c",
    "market": "crypto",
    # 🔴 这是**实验基线**，不是"已验证的改进版"；与 crypto_magic_r5 是**并列**关系，不是替代/升级。
    "desc": "MagicR5c 实验基线 · panic 腿=只持 1 根 + 固定 20% 止损 + 15min 判定（AB 三条件）；"
            "🔴 OOS 验证判**过拟合**（OOS Δ −17.73pp / 机制占比 −3.2%~−16.1%），详见 NOTES.md",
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
        "lb_lev": 3.0,
        "pn_lev": 3.0,
        "ub_lev": 3.0,
        # 各腿 adverse 价格止损幅度（四腿同一口径 20%）
        "lb_stop": 0.20,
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
        # 🔴 2026-11-20 出场语义声明（老板令「策略声明 / 监控展示 / 策略行为」三处对齐；
        #    正本 = 缺陷单 DEF-20261103-19）。**只是声明，不改任何行为、不改进参数值。**
        #    · 本文件是**多腿合一**：每腿各自持有上限（sh_hold_bars=40 / pn_hold_bars=1 /
        #      ub_hold_bars=4；lb 腿按布林出场，无独立 hold 旋钮）。
        #    · sh 腿是「span 并集」语义（连续触发时覆盖终点一路后推、signal 恒 -1）⇒
        #      **合并仓位既没有单一持仓上限、也没有单一平仓触发价**。
        #    · 监控只在 `exit_semantics == "span_union"` 时改写话术；这里刻意写 `per_leg`
        #      ⇒ 不把单腿的「单段上限」话术套到合并仓位上。
        #    · 这三个键**不是决策列**、引擎不读、不进 SQL ⇒ 不影响回测读数。
        "exit_semantics": "per_leg",
        "exit_semantics_ref": "DEF-20261103-19",
        "exit_semantics_text": (
            "多腿合一：每腿各自持有上限（sh 40 根 4h、pn 1 根、ub 4 根 4h、lb 按布林出场）；"
            "sh 腿连续触发按 span 并集叠加 ⇒ 合并仓位无单一持仓上限、也无单一平仓触发价"
        ),
    },
}

REQUIRES = {"fields": [], "warmup_bars": 0}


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
    SELECT g.ts_code, g.time,
           CAST(CASE WHEN g.time >= TIMESTAMP '__SH_SIGNAL_FROM__' AND c.rn IS NOT NULL THEN -1 ELSE 0 END AS INTEGER) AS signal,
           -coalesce(c.ev_ret5, 0.0) AS prio,
           -- 流动性分档乘数：乘在**保证金 frac** 上（缺省 sh_liq_mult = 1.0 ⇒ 恒 1.0，与重构前完全一致）
           CASE WHEN g.qv20 >= __SH_LIQ_QV_TH__ THEN __SH_LIQ_MULT__ ELSE 1.0 END AS liq_mult
    FROM g LEFT JOIN cover c ON c.ts_code = g.ts_code AND c.rn = g.rn
    ORDER BY g.time, g.ts_code
    )
    -- ═══ 腿「lb」 ← crypto_boll_lb_4h.py@544a733eff9134e2（跨腿 prio=-100.0）
    , lb_s AS (
WITH base AS (
      SELECT ts_code, time, open, close, funding_3d,
             row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn,
             avg(close) OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN __LB_WIN_M1__ PRECEDING AND CURRENT ROW) AS ma20,
             stddev_samp(close) OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN __LB_WIN_M1__ PRECEDING AND CURRENT ROW) AS sd20
      FROM b4
    ), r AS (
      SELECT ts_code, time, open, close, rn, ma20, funding_3d,
             (ma20 - __LB_SD_MULT__ * sd20) / NULLIF(close, 0) AS ratio
      FROM base WHERE ma20 IS NOT NULL AND sd20 IS NOT NULL
    ), t AS (
      -- ⚠️ 拥挤度闸（lb_funding_max=0.0008，r4b 的 leg_params 覆盖值）**逐字保留** ——
      --    第一版我漏了它，惰性对照立刻判红（+2729.43% vs 基准 +2912.29%，682,726 vs 686,192 边沿）。
      SELECT ts_code, time, close, rn, ma20, ratio,
             CASE WHEN ratio >= __LB_RATIO_MIN__ AND funding_3d IS NOT NULL AND funding_3d <= __LB_FUNDING_MAX__ THEN 1 ELSE 0 END AS trig
      FROM r
    ), h AS (
      SELECT ts_code, time, close, rn, ratio, trig,
             CASE WHEN close >= ma20 THEN 1 ELSE 0 END AS back_above
      FROM t
    ), st AS (
      SELECT *,
             max(CASE WHEN trig = 1 THEN rn END) OVER w AS last_trig_rn,
             max(CASE WHEN trig = 1 THEN time END) OVER w AS last_trig,
             max(CASE WHEN back_above = 1 THEN time END) OVER w AS last_back
      FROM h
      WINDOW w AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
    ), ep AS (
      -- 本游程开仓价 = 「最近一次触发」的**下一根开盘**（与引擎 next_open 成交同价）
      SELECT s.ts_code, s.time, s.close, s.rn, s.ratio,
             s.last_trig_rn, s.last_trig, s.last_back, b.open AS entry_px
      FROM st s LEFT JOIN (SELECT ts_code, rn, open FROM base) b
        ON b.ts_code = s.ts_code AND b.rn = s.last_trig_rn + 1
    ), sb AS (
      -- ★ 本阶段的**唯一结构改动**：给 lb 腿加"adverse 价格止损"出口（收盘价判定，与引擎 next_open 成交一致）
      SELECT *,
             CASE WHEN entry_px IS NOT NULL AND rn > last_trig_rn AND entry_px > 0
                   AND close <= entry_px * (1.0 - __LB_STOP__) THEN 1 ELSE 0 END AS stop_hit
      FROM ep
    ), sx AS (
      SELECT *,
             max(CASE WHEN stop_hit = 1 THEN time END) OVER w AS last_stop
      FROM sb
      WINDOW w AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
    ), k AS (
      SELECT *, (last_trig IS NOT NULL
                 AND (last_back IS NULL OR last_trig > last_back)
                 AND (last_stop IS NULL OR last_trig > last_stop)) AS held
      FROM sx WHERE time >= TIMESTAMP '__TRADE_START__'
    )
    SELECT ts_code, time, CASE WHEN held THEN 1 ELSE 0 END AS signal,
           ratio AS prio
    FROM k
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
    SELECT ts_code, time, signal, prio, t_exit FROM ranked
    WHERE signal = 0 OR ord <= __PN_RANK_CAP__
    ORDER BY time, ts_code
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
    SELECT ts_code, time,
           CASE WHEN last_entry_t IS NOT NULL
                 AND time >= last_entry_t
                 AND (last_exit IS NULL OR last_entry_t > last_exit)
                THEN 1 ELSE 0 END AS signal,
           (ma_b + __UB_BOLL_K__ * sd_b) / NULLIF(close, 0) AS prio
    FROM kk
    ORDER BY time, ts_code
    ),
    -- ── panic 持仓区间（pn_exit_own）：直接取递归 walk 的 kept.t0 / kept.t_exit ──
    --    ⚠️ 两个端点都已是**决策时刻**口径（见 plan2），跨层比较**不再**补 *_phase。
    panic_span AS (
      SELECT ts_code, time AS t0, t_exit FROM panic_s WHERE signal = 1
    ),
    -- ── 调度层 ①：合并成候选集（每腿每 bar 一行）──
    u AS (
    SELECT 'sh' AS leg, ts_code, time, signal,
           CAST(__SH_FRAC__ AS DOUBLE) * liq_mult AS w_leg,
           CAST(-1000.0 + coalesce(prio, 0) AS DOUBLE) AS prio,
           CAST(__SH_LEV__ AS DOUBLE) AS leverage
    -- 🔴 腿开关的**唯一**切点：关掉的腿在本分支输出 0 行 ⇒ 一行都不进 `u`（详见文件头「四腿独立开关」）
    FROM (SELECT ts_code, time + INTERVAL __SH_PHASE__ SECOND AS time, signal, prio, liq_mult
          FROM sh_s WHERE __LEG_SH_ON__) sh_s
    UNION ALL
    SELECT 'lb' AS leg, ts_code, time, signal,
           CAST(__LB_FRAC__ AS DOUBLE) AS w_leg,
           CAST(-100.0 + coalesce(prio, 0) AS DOUBLE) AS prio,
           CAST(__LB_LEV__ AS DOUBLE) AS leverage
    FROM (SELECT ts_code, time + INTERVAL __LB_PHASE__ SECOND AS time, signal, prio
          FROM lb_s WHERE __LEG_LB_ON__) lb_s
    UNION ALL
    SELECT 'panic' AS leg, ts_code, time, signal,
           CAST(__PN_FRAC__ AS DOUBLE) AS w_leg,
           CAST(0.0 + coalesce(prio, 0) AS DOUBLE) AS prio,
           CAST(__PN_LEV__ AS DOUBLE) AS leverage
    -- ⚠️ panic 的 time 在 panic_s 内部就已是**决策时刻**（4h 档 = 桶末 / 15m 档 = 触发+15min）
    --    ⇒ 这里**不再**加 `pn_phase`（加了会让 15m 档的出场推迟到下一个 4h 边界）。
    FROM (SELECT ts_code, time, signal, prio
          FROM panic_s WHERE __LEG_PN_ON__) panic_s
    UNION ALL
    SELECT 'ub' AS leg, ts_code, time, signal,
           CAST(__UB_FRAC__ AS DOUBLE) AS w_leg,
           CAST(100.0 + coalesce(prio, 0) AS DOUBLE) AS prio,
           CAST(__UB_LEV__ AS DOUBLE) AS leverage
    FROM (SELECT ts_code, time + INTERVAL __UB_PHASE__ SECOND AS time, signal, prio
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
             b.prio, b.leverage
      FROM best b WHERE b.rn = 1
      UNION ALL
      -- ── 调度层 ②：本 bar 没有任何腿想法 ⇒ **目标权重 ≈ 0**（`weight` = 目标语义：清了就平；
      --    `frac` 是"开仓/加仓多少保证金"，**没有平仓语义** ⇒ 平仓这一路必须留 weight）──
      SELECT u.ts_code, u.time, 0 AS signal, CAST(NULL AS DOUBLE) AS frac,
             0.000001 AS weight, 9.0 AS prio, u.leverage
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
    SELECT ts_code, time, CAST(signal AS INTEGER) AS signal, frac, weight, prio, leverage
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

    if params["pn_exit_own"]:
        if not flags["leg_pn_on"]:
            raise ValueError("pn_exit_own=True 要求 leg_pn_on=True"
                             "（panic 腿关掉就没有持仓区间可豁免）— fail-closed")
        _check_panic_span(ctx, sql)
    return ctx.sql_signal(sql)

