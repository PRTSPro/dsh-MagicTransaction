---
name: strategy-dev
description: 'A-data 策略开发手册(E:\A-data，对策略文件本身负责——建/改/迭代/上线)。Use when 用户要写个策略/新策略上机/改策略/迭代策略/调参再跑/跑研发循环 loop/回应审阅门/确认上线/问防前视与信号形态怎么写/看策略文件结构/配仓位协议，或提到 CONFIG、REQUIRES、signals(ctx)、decide、manage(ctx)、params_override、loop init·step·review、NOTES.md、weight/qty/frac、六道闸。回测怎么跑/复现/产物解读走 backtest-cli；股票池走 pool-cli；行情与指标数据走 data-cli。'
---

# A-data 策略开发手册(strategy-dev)

> 代码正本 `apps\strategy\loader.py`(CONFIG/REQUIRES 契约) · `runner.py`(信号→决策) ·
> `managed.py`/`managed_crypto.py`/`managed_fut.py`(manage 契约与 ctx API) · `loop.py`(研发循环状态机) · `gates.py`(六道闸体检)。
> 策略文件在 `apps\strategy\examples\{ashare,crypto,fut}\`(**目录即域**,`loader._check_domain_dir` 强制校验目录与 universe 一致);
> 策略级结论写产物区 `<策略名>\NOTES.md`。契约正本 `.agents\docs\策略层契约.md`；方法论正本 `.agents\docs\因子系统.md` §18。
> **本文件=铁律+路由**，细节按 §2 读 references\，不全文扫描。

## 0. 铁律(动策略文件前先过一遍)

1. **防前视三机制**:①策略只允许向后窗口(rolling/`shift` 负向)——改未来 bar,前段信号必须**逐位不变**(tests 有反例);②信号→成交错位强制在撮合层(T+1 开盘);
   ③逐 bar 交互回放走 sim_train 的 asof 截断。财务/公告类 PIT 列不得在信号 SQL 现算:直连模式用口径正本 `apps\strategy\fin_sql\fin_point_views.sql` 的事件表(`fin2.fin_ttm_ev`/`fin_share_ev`,事件溯源 PIT,由 `scripts\v2\落地\财务时点事件落地.py` 在财务日更后重建),**信号 SQL 只读列、不做财务计算**。

2. **上线须人显式确认**:loop 审阅点 `candidate` 超时默认 **reject**(hypothesis=confirm / conclusion=iterate);**Agent 不得代替人 confirm 上线**。
3. **信号/出场分离**:`signals(ctx)` 只出 0/1 边沿(0→1=buy、1→0=sell);有状态的出场/风控/仓位写 `manage(ctx)`(决策原语只登记,统一 merge → 终跑执行)。
4. **参数规范**:可调点全在 `CONFIG["params"]` 且给默认值,调参走 `params_override` **不改文件** —— 覆盖写回 CONFIG 本体(manage/signals 读的就是它;
   改 `strat.params` 副本**无效**,踩过);**未知键 → bad_args**(`loader.apply_params_override` 校验,防拼错静默失效);逻辑体内零散可调字面量禁止(开关/模式选择同规)。
5. **阈值边沿对 ulp 敏感**:数值恰好落在门槛(如 pct_chg=4.00%)时,末位 2e-16 差即翻转信号(2026-09-27 实锤:等价数据源重构翻转 1 条边沿)。跨数据源对拍策略时,刀锋差异须留痕。
6. **策略内禁止逐事件全表操作**:单标的序列用 `ctx.code_bars(code)`(零拷贝切片)、单点取值用 `ctx.field(...)`(段内二分);
   旧式"每事件 filter/copy 全表"是单轮数百秒级性能事故源(实测单轮 manage 白烧 ~240s)。资源纪律见 AGENTS.md 硬约束 8。
7. **消费查询直连 lake,不再有镜像层**(在役 9 库):读行情/指标一律走 `scripts\v2\lakedb.py` 的 `lake_attach` 或 `apps\strategy\dblink.py`;
   **`mirror\minute_v2.duckdb` 与 `mirror\indicators.duckdb` 都已退役**(原日更 ⑨b `md_tools mirror --verify` 步骤取消);lake MVCC 下常驻只读不再阻塞写入方,
   **读写都是同一份 lake,无需双通道**;回滚/对拍用 `ADATA_DB_MODE=legacy`(全局)或各消费点 env(`STRATEGY_IND_DB`/`SIM_TRAIN_DB_IND`,覆盖点见 `dblink.py`)。
8. **数据源选择**:回测 bars 一律 `bars="lake"`(业务层现场装配**双视图**:`open/high/low/close`=后复权做信号与指标、`raw_*`(+别名 `close_raw`)=原始价做撮合/涨跌停/手数/资金,
   无 f_end 缩放;预热起点写 `CONFIG["bars_start"]`,衍生列走 `CONFIG["fin_sql"]` 视图 SQL,挂载与事件表新鲜度由 `dblink.py` 守门);`"lake2"` 为等价历史别名;
   **除权除息会计层默认开启**(消费 `D:\A-data\fact\xdxr\`,`--no-xdxr` 关闭);分钟级 `bars_intraday="lake[:5min|:15min|:30min]"`(缺省 5min,2009-01-05 起)。
   加密/期货策略在 `CONFIG["bars"]` 声明 `crypto[:freq]` / `fut[:1d]`(**不声明就回落 A 股 lake 报错**)。
   **`bars="kline"`/冻结库 `ducklake_bt` 已退役**(fail fast);事件表过期会在消费时报错并给出重建命令,**禁止绕过水位检查**。
9. **多标的组合的仓位口径**:引擎缺省买入 = 「**可用现金 × pct_per_position**」**逐笔顺序扣减** ⇒ K 只组合权重**几何递减**,实测 8 只组合 top1 权重 **0.80**(≈单资产),
   且结果对买入顺序(`prio`)从 **−12% 摆到 +107%** —— **不能用它表达等权组合**。✅ **正解 = `weight` 协议(契约 v6,
   v7 扩到加密)**:信号 SQL 直接输出 `weight` 列 = **目标权重**(占权益),引擎按「权益×weight − 该标的已有市值」补买 ⇒ K 只等权直接写 `1/K`(实测 5 只各 0.2 ⇒ 每只成交 **20%±2%**、
   顺序敏感性 **8.76% → 1.29%**)。⚠️ 旧 `qty` 协议仍可用但要自己估 NAV;**优先 `weight`**;`weight ∉ [0,1]` 与「目标已满足」都**拒单**(不静默退回 0.95)。
   另有 **manage 目标仓位原语**(`buy/target_qty/target_value/target_weight`,契约 v5,§references 契约速查 §8.4)。加密域两个可选列 `leverage`/`close_frac`;
   加密 manage 用 `target_weight/target_notional/reduce/exit_scale`(**整数 qty 对 BTC 级价位不可用**)。正本 → `.agents\docs\策略层契约.md` §2.4/§2.5。
10. **池成员过滤只能作用在候选,不能作用在信号序列**:若 `src` 就按 `in_universe` 过滤,标的**掉出池后行整体消失** ⇒ runner 的 lag 边沿看不到 1→0 ⇒ **卖出决策永不产生** ⇒ 僵尸持仓占满 `max_positions`(实测:8 槽位被 6 只僵尸占死、138 次「仓位已满」、目标集与实持交集掉到 2/8,得出 +36% 的假结果)。正解:`src` = 全物化码,**只有候选 CTE 才要求 `in_universe`**(卖出侧也不看成分)。**判据(回归 `tests\test_etf_source.py` E5)**:信号行数 == bars 行数、非成分日仍在序列里、掉出池留下 1→0 卖出边沿。2026-10-11 同批修复 4 个策略(`b2_lowvol` 是**实质修复**:A 池 +80.66% → **+72.44%**,B/C 逐位不变;台账见其 `NOTES.md` §六.3)。

11. **长文件改动一律用 `edit`(定点替换),禁止 read→write 回写**:`read` 的返回**可能被截断**(实测 834 行的 `pipeline.py` 只回 781 行)⇒ 拼回去 `write` 会**静默截断文件**。
   判据:`lines.length == totalLines` 才允许整文件重写。
12. 🔴 **引擎没有 `stop_loss`/`take_profit` 列**:信号 SQL 写 `… AS stop_loss` 会被**静默丢弃**(实测某策略的 15% 硬止损**从未生效**)⇒ 2026-10-27 起两侧都拦:写入侧 stderr 点名 + 落 `run.json.extra_cols`;引擎侧带该列 ⇒ **rc=2**。止损止盈一律在 `manage()` 或信号状态机里实现。诊断列要用 `c<三位数字>_*` 写法(`c000_hold_days`)。正本 → `.agents\docs\策略层契约.md` §9.3。
13. 🔴 **策略必须「运行期自包含」—— 不允许对其它策略/文件有依赖**(老板 2026-11-02 定，原话：「所有策略必须自包含，不允许对其他策略有依赖 …… 这个策略我以后是要部署上线的，你对其他策略有依赖，那怎么把其他策略一起部署上线呢？」)。
    判据一句话：**把这个 .py 单独拷到任意目录，`--strategy <它>` 必须跑出逐位相同的结果**。
    - **禁止（运行期）**：`import`/`from … import`（含包内相对导入 `from .errors import BadArgs`）、裸 `open()` / `.read_text()` / `.read_csv()`、`__file__` 定位。
      理由：`远端实盘.py deploy-strategy` 只往容器传**单个 .py**；有运行期依赖就得把整棵仓库搬过去，部署不成立。
    - **允许（构建期）**：组合策略由 `apps\strategy\compose.py` 从腿文件生成 —— 生成时当然要读腿文件，那是**构建动作**；
      腿的 SQL 被**逐字内联**进产物 ⇒ 产物本身仍是自包含的（`crypto_magic_r4/4b` 即此形态，2026-11-02 实测：单独拷到隔离目录重跑，年化/MDD/成交数与原地逐位相同）。
    - **判据（能变红）**：门禁「策略契约」域 ④ `scripts\v2\策略契约\契约门禁.py::judge_selfcontained`（AST 解析，扫 `apps/strategy/examples/**/*.py`；
      无条件自证 5 例：干净→过、`ctx.open(...)`→过、`import`→红、裸 `open()`→红、`__file__`→红）。
      ⚠️ `ctx.open(sym,"long",frac=…)` 是**策略 API 开仓**，不是文件 IO —— 判据按 AST 区分 `Name` vs `Attribute`，别用正则一刀切（会假阳性）。
    - 实测反例：`examples\ashare\t_weight_demo.py` 曾有 `from .errors import BadArgs`（死代码分支，2026-11-02 已改 `ValueError`）。
14. 🔴 **换频率（日线→1h 等）必须按「K 线根数不变」搬，先写换算表再动代码**（老板 2026-11-05 一天内纠了 4 次；
    最后一句：「不是，你的换算不应该是**按照 K 线根数来算**吗? 多窗口变成 15，20，25，30，35 小时 波动率窗口 30 小时 市场闸 100 小时?」）。
    - **口径**：`windows` / `vol_win` / `gate_ma` 的单位是**根数**，不是日历时间 ⇒ 日线 15/20/25/30/35 根
      → 1h **也是 15/20/25/30/35 根**（= 15~35 小时）。**禁止 ×24 的"日历时间等价换算"**（15 天→360 根），
      那正是老板否掉的机械换算。
    - **必须**：迁移前把对照表（含 `vol_win`=30 / `gate_ma`=100）写进策略 `NOTES.md` 或任务报告；表格缺行 ⇒ 迁移还没开始。
    - **必须**：根数搬过去后，**阈值 / 止损止盈 / 持有期 / 确认根数**这些"以根为单位"的结构量逐个显式表态
      （照搬 or 重新设计），**不许用"什么都不动"当默认**（同族陷阱：把"名义不变"当默认，见方法论 §4.5）。
    - 判据（能红）：`%PY% scripts\v2\质检\交付口径体检.py --doc .agents\docs\策略研发方法论.md`
      （F2 任一行「1h 根数 ≠ 日线根数」⇒ rc=1）。口径正本 → `.agents\docs\策略研发方法论.md` §5.5。
15. 🔴 **交付前必跑 B1/B2 可读性判据**（2026-11-08 加）：策略/回测交付给老板看之前，
    `%PY% scripts\v2\质检\交付口径体检.py --md <交付文件>` 必须过。
    - **B1 术语门**：`prio`/`weight_rebalance`/`frac`/`qty`/`notional`/`槽位`/`腿` 这类词，同一文件里
      **必须先给人话定义**（`术语（说明）` / `术语：说明` / `真实口径（内部名 X）`）。
      老板 2026-11-07/08 连问四句（「你站回入场价什么意思」「你止盈设的是多大的窗口」）
      全是术语没落地 ⇒ 交付数字再全也算没讲清。
    - **B2 解读门**：策略/回测类交付要给**一张 ≥20KB 的图**或**一句「这张图/这段数说明什么」**（≥20 字含数字）。
    - 口径正本 → `.agents\docs\回测产物规范.md` ★「术语与解读（B1/B2）」。
16. 🔴 **写策略时就把「人话名」写进 NOTES/交付**：`CONFIG.params` 里的键名是内部名，
    交付里第一次出现时写成 `键名（人话：一句话）` —— 否则 B1 会判红，而这正是老板反复追问的那类。
    （同族：硬性约定 3b 不许拿内部字段名代替真实口径。）


## 1. 命令面(loop 研发循环;`%PY%` = `E:\A-data\.venv\Scripts\python.exe`)

```bat
:: 两种等价入口：统一入口(任意 cwd) = %PY% scripts\v2\adata.py app strategy <子命令>
:: 传统写法 = cd E:\A-data\apps && %PY% -m strategy <子命令>（策略路径可相对，2026-10-26 起）
%PY% scripts\v2\adata.py app strategy loop init    --work <dir> --name <n> [--baseline-id ID] [--json]
%PY% ... loop status|resume|journal --work <dir> [--json]
%PY% ... loop step    --work <dir> <step> [--payload JSON | --payload-file F] [--ttl MIN] [--json]
%PY% ... loop iterate --work <dir> [--json]     :: 审阅B 回应后开下一轮(round+1)
%PY% ... loop review  --work <dir> --action confirm|rewrite|reject [--note TEXT] [--json]
```

- 线性步序 `hypothesis →[审阅A]→ code → backtest → feedback → conclusion →[审阅B]→ done|iterate`(`loop.py` 的 `STEPS`;审阅A 由 hypothesis 步产出、审阅B 由 conclusion 步产出);`loop step backtest` 自动接管管线(**close 模式 + defer0**,与终跑五件套不同,见 backtest-cli)。
- 卡住处置:`loop status` 看停在哪步 → `loop resume` 续跑 → `loop review` 回应审阅门 → `loop iterate` 开下一轮 → `loop journal` 回放全部事件(决策依据可审计)。

## 2. 任务路由(做什么 → 读哪份)

| 任务 | 读 |
|:--|:--|
| 新策略从零到回测(七步工作流) | references\策略开发循环.md §2 |
| 写策略信号(单条件/滞回状态机/事件驱动形态库) | references\策略开发循环.md §3 |
| 策略文件契约(CONFIG/REQUIRES)与 ctx API 速查 | references\策略开发循环.md §4 |
| **契约速查**(CONFIG 全键/`signals`·`decide`·`manage` 契约/ctx 原语表/口径正本索引) | references\契约速查.md |
| 审阅门语义/回测步口径/卡住处置 | references\策略开发循环.md §1 |
| 策略性能与刀锋纪律 / **六道闸上线体检**（`… app strategy gates --strategy F`，缺闸/空实测/机械判据都红） | 性能 → references\策略开发循环.md §5；**闸 0~6 判据与台账格式 → `apps\strategy\gates.py` 头部 + `.agents\docs\因子系统.md` §18** |
| **研究方法流程**（立项四问 / 资产适配矩阵 / 研究设计 / 五层归因 / 参数 vs 逻辑 / 口径前置 / 验证阶梯 / 上线与下线判据） | `.agents\docs\策略研发方法论.md` |
| **策略库布局 / 正式版声明**（家族目录：根=正式、`versions\`=迭代；`.spec.json` 写逻辑·入场·出场·参数；升降级怎么挪） | `.agents\docs\策略研发方法论.md` §9 + `apps\strategy\layout.py` 头部；判据 = 门禁「策略库布局」 |
| **结果不好、想再调一轮**（先归因到"哪一层"，再决定调参还是改逻辑；禁止拿实现层失败当方向证伪） | `.agents\docs\策略研发方法论.md` §4.4 + §5 |
| **仓位表达**（`weight` 目标权重 / `qty` / `frac` 三者怎么选 + 目标仓位原语） | references\契约速查.md §8 |
| **模拟盘**（逐日推进 + 真实账户；`… app strategy paper --dir <账户目录>`） | references\契约速查.md §8.0 |
| 回测怎么跑/复现/产物解读/数据源/寻优·验证 | 技能 **backtest-cli** |
| 股票池(pool:/csv: 与区间语义) | 技能 **pool-cli** |
| 行情/指标/财务数据本身 | 技能 **data-cli** |

## 3. 改本域代码时(维护策略层)

- 退出码映射 `BadArgs→2 / StrategyError→1 / 兜底→3`,envelope 照抄 `apps\strategy\cli.py` 的 `_ok()/_err()` 不改 schema;**口径变更(费用/舍入/撮合规则)必须走 `crates\sim_core`**(sim_train_rs 与 strategy_rs 共用,防口径分裂),两侧 golden 互验后才能动引擎;改完四环必过。
- 任何策略层代码改动后跑 `apps\strategy\tests\run_all.py`(总入口;**套件数以实跑为准**,2026-10-30 自报 **48 套**——`--only __none__` 会打印可选套件全表;退出码 0/1 可直接作门禁)。⚠️ 2026-10-01 起才有总入口 —— 此前只跑 `run_tests.py`,另几个文件长期无人跑,`test_manage.py` 曾有 1 个 FAIL 未被发现。改了管线**必做重放对拍**(同一 decisions + 同引擎参数重放必须**逐位复现** perf;比较决策用 `verify repro`)。
- `apps\strategy` **已于 2026-11-11 并入主仓**（subtree，270 提交全保留、原 `.git` 已归档）；仓内现在**只剩 `apps/sim_train/` 一个独立本地仓**（主仓 ignore、永不推送，提交带 `git -c safe.directory=...`）。⚠️ 2026-11-22 之前本行写"apps\strategy 是独立本地仓"= **文档漂移**，已按仓库事实改正。
