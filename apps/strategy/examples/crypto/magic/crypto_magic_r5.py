# -*- coding: utf-8 -*-
"""crypto_magic_r5.py —— Magic R5（**版本B = 四腿全部 3x**）· 正式注册策略文件。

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
    "name": "crypto_magic_r5",
    "market": "crypto",
    # 版本B 的说话方式：四腿全 3x；闸只有保证金闸 1.00（不触发），敞口闸不声明
    "desc": "MagicR5 注册版（版本B）· 四腿全 3x + 四腿 20% adverse 止损 + 保证金闸 1.00",
    "bars": "crypto:15m",
    "freq": "15min",
    "period": ["20240201", "20261030"],
    "funding": "live",
    # 🔴 行为敏感校准常量（不是上市日期）：装载起点的绝对锚，决定 rn 门槛何时打开。语义与取值都不许动。
    "bars_start": "20230920",
    "crypto_columns": ["funding_3d"],
    "universe": ["crypto:1000BONKUSDT,1000LUNCUSDT,1000PEPEUSDT,1000SHIBUSDT,AAVEUSDT,ADAUSDT,APEUSDT,APTUSDT,ARBUSDT,ARKUSDT,ATOMUSDT,AVAXUSDT,AXSUSDT,BCHUSDT,BIGTIMEUSDT,BLURUSDT,BNBUSDT,BTCUSDT,CFXUSDT,DOGEUSDT,DOTUSDT,DYDXUSDT,EGLDUSDT,ETCUSDT,ETHUSDT,FETUSDT,FILUSDT,GALAUSDT,GASUSDT,GMTUSDT,ICPUSDT,IMXUSDT,INJUSDT,IOTAUSDT,LDOUSDT,LINKUSDT,LTCUSDT,LUNA2USDT,MASKUSDT,MEMEUSDT,MINAUSDT,NEARUSDT,OPUSDT,ORDIUSDT,PYTHUSDT,RUNEUSDT,SANDUSDT,SEIUSDT,SOLUSDT,STXUSDT,SUIUSDT,SUSHIUSDT,TIAUSDT,TRBUSDT,UNIUSDT,WLDUSDT,XRPUSDT,YFIUSDT"],
    "params": {
        # ══════════════ 引擎 / 装配层（非 SQL，引擎读）══════════════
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
        "pn_hold_bars": 3,           # 最长持有根数（⚠️ 止损扫描深度仍是硬编码 3 根，改它须同步 3 个 CASE）
        "pn_rank_cap": 10,           # 同 bar 最多开仓名次（按 prio 降序）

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
        #    · 本文件是**多腿合一**：每腿各自持有上限（sh_hold_bars=40 / pn_hold_bars=3 /
        #      ub_hold_bars=4；lb 腿按布林出场，无独立 hold 旋钮）。
        #    · sh 腿是「span 并集」语义（连续触发时覆盖终点一路后推、signal 恒 -1）⇒
        #      **合并仓位既没有单一持仓上限、也没有单一平仓触发价**。
        #    · 监控只在 `exit_semantics == "span_union"` 时改写话术；这里刻意写 `per_leg`
        #      ⇒ 不把单腿的「单段上限」话术套到合并仓位上。
        #    · 这三个键**不是决策列**、引擎不读、不进 SQL ⇒ 不影响回测读数。
        "exit_semantics": "per_leg",
        "exit_semantics_ref": "DEF-20261103-19",
        "exit_semantics_text": (
            "多腿合一：每腿各自持有上限（sh 40 根 4h、pn 3 根、ub 4 根 4h、lb 按布林出场）；"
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


# ───────────────────────── 信号 SQL（唯一一份；参数由 _render 注入）─────────────────────────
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
      SELECT p.ts_code, p.t0, p.sig, p.prio, p.k, po.open AS entry_px,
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
    ), plan2 AS (
      SELECT p.ts_code, p.t0, p.sig, p.prio, p.r_exit, p.k, x2.time AS t_exit
      FROM plan p LEFT JOIN x x2 ON x2.ts_code = p.ts_code AND x2.rn = p.r_exit
    ), walk AS (
      SELECT ts_code, k, t0, r_exit, t_exit, t_exit AS last_exit, sig, prio, TRUE AS kept
      FROM plan2 WHERE k = 1
      UNION ALL
      SELECT n.ts_code, n.k, n.t0, n.r_exit, n.t_exit,
             CASE WHEN n.t0 > w.last_exit THEN n.t_exit ELSE w.last_exit END,
             n.sig, n.prio, (n.t0 > w.last_exit)
      FROM walk w JOIN plan2 n ON n.ts_code = w.ts_code AND n.k = w.k + 1
    ), kept AS (SELECT ts_code, t0, t_exit, sig, prio FROM walk WHERE kept),
    raw AS (
      -- 腿内逆 σ 定仓（0.06×LEAST(2,GREATEST(.5,.04/sig))）从未被调度层读取 ⇒ 已删（sig 保留为诊断量）
      SELECT ts_code, t0 AS time, 1 AS signal, prio FROM kept
      UNION ALL
      SELECT ts_code, t_exit AS time, 0 AS signal, prio FROM kept
    ), ranked AS (
      SELECT *, row_number() OVER (PARTITION BY time, signal ORDER BY prio DESC, ts_code) AS ord FROM raw
    )
    SELECT ts_code, time, signal, prio FROM ranked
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
    FROM (SELECT ts_code, time + INTERVAL __PN_PHASE__ SECOND AS time, signal, prio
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
    )
    -- 两列都在、但**每行只填一列**（开仓 → frac；平仓 → weight）⇒ 满足"定仓只许一列"的策略层闸
    SELECT ts_code, time, CAST(signal AS INTEGER) AS signal, frac, weight, prio, leverage
    FROM out_rows ORDER BY time, ts_code
"""


def signals(ctx):
    """出信号：腿开关校验 + SQL 模板 + CONFIG.params 注参（无 import / 无文件 IO / 无 __file__）。"""
    params = dict(CONFIG["params"])
    params.update(_leg_flags(params))       # 归一成严格 bool，并拦「四腿全关」
    return ctx.sql_signal(_render(SQL_TEMPLATE, params))

