---
name: strategy-dev
description: A-data 策略开发手册(E:\A-data,对策略文件本身负责——建/改/迭代/上线)。本技能应在用户要求"写个策略/新策略上机"、"改策略/迭代策略/调参数再跑"、"跑研发循环/loop/回应审阅门/确认上线"、"防前视/信号形态/滞回/事件驱动怎么写"、"策略文件结构",或提到 CONFIG、REQUIRES、signals(ctx)、decide、manage(ctx)、params_override、loop init/step/review、NOTES.md 时使用。回测怎么跑/复现/产物解读走 backtest-cli;股票池走 pool-cli;行情与指标数据走 data-cli。 当用户说「写个策略/改策略/迭代策略/新策略上机/上线确认/策略文件怎么写/信号防前视/研发循环/loop」等,或 Agent 需要新建、修改 E:\A-data\apps\strategy\examples\{ashare,crypto}\ 下的策略文件、驱动 loop 研发循环时。回测执行与产物解读走 backtest-cli。

---

# A-data 策略开发手册(strategy-dev)

> 代码正本:`apps\strategy\loader.py`(CONFIG/REQUIRES 契约)、`runner.py`(信号→决策)、
> `managed.py`(manage 契约与 ctx API)、`loop.py`(研发循环状态机)。
> 策略文件在 `apps\strategy\examples\{ashare,crypto}\`(**按域分目录**:A 股 / 加密,loader 强制校验目录与 universe 一致);策略级结论写产物区 `<策略名>\NOTES.md`。
> **本文件=铁律+路由**,细节按 §2 读 references\,不全文扫描。

## 0. 铁律(动策略文件前先过一遍)

1. **防前视三机制**:①策略只允许向后窗口(rolling/`shift` 负向)——改未来 bar,前段信号必须
   **逐位不变**(tests 验收①有反例测试);②信号→成交错位强制在撮合层(T+1 开盘);
   ③逐 bar 交互回放走 sim_train 的 asof 截断。财务/公告类 PIT 列不得在信号 SQL 现算:
   直连模式用口径正本 `apps\strategy\fin_sql\fin_point_views.sql` 的事件表
   (`fin2.fin_ttm_ev`/`fin_share_ev`,事件溯源 PIT,由 `scripts\v2\落地\财务时点事件落地.py`
   在财务日更后重建),**信号 SQL 只读列、不做财务计算**。
2. **上线须人显式确认**:loop 审阅点 `candidate` 超时默认 **reject**(hypothesis=confirm /
   conclusion=iterate);**Agent 不得代替人 confirm 上线**。
3. **信号/出场分离**:`signals(ctx)` 只出 0/1 边沿(0→1=buy、1→0=sell);有状态的出场/风控/仓位
   写 `manage(ctx)`(决策原语只登记,统一 merge → 终跑执行)。
4. **参数规范（2026-09-27 定）：可调点全在 `CONFIG["params"]` 且给默认值，调参走
   `params_override` 不改文件** —— 覆盖写回 CONFIG 本体（manage/signals 读的就是它；
   改 `strat.params` 副本无效，踩过）；**未知键 → bad_args**（`loader.apply_params_override`
   校验，防拼错静默失效）；逻辑体内零散可调字面量禁止（开关/模式选择同规；新增调参点 =
   先在 params 加默认值——仅"新增"时才动文件）。
5. **阈值边沿对 ulp 敏感**:数值恰好落在门槛(如 pct_chg=4.00%)时,末位 2e-16 差即翻转信号
   (2026-09-27 实锤:等价数据源重构翻转 1 条边沿)。跨数据源对拍策略时,刀锋差异须留痕。
6. **策略内禁止逐事件全表操作**:单标的序列用 `ctx.code_bars(code)`(零拷贝切片)、单点取值用
   `ctx.field(...)`(段内二分);旧式"每事件 filter/copy 全表"是单轮数百秒级性能事故源。
   资源与性能纪律见 AGENTS.md 硬约束 8。
7. **消费查询直连 lake,不再有镜像层**（**在役 9 库**全 lake:biz/fin/idx/pools/ind/crypto/ann/rep/fut;crypto 2026-10-02、ann 2026-10-05 加入;
   `bt` 注册项暂留、目录已删）:读行情/指标一律走
   `scripts\v2\lakedb.py` 的 `lake_attach`（biz/ind/… ）或 `apps\strategy\dblink.py`，
   **`mirror\minute_v2.duckdb` 与 `mirror\indicators.duckdb` 都已退役**（原日更 ⑨b `md_tools mirror --verify`
   步骤取消）;lake MVCC 下常驻只读不再阻塞写入方,**读写都是同一份 lake,无需双通道**;
   回滚/对拍用 `ADATA_DB_MODE=legacy`（全局）或各消费点 env（`STRATEGY_IND_DB`/`SIM_TRAIN_DB_IND`，
   覆盖点见 `apps\strategy\dblink.py`）。
8. **数据源选择（2026-09-28 直连改造 / 2026-09-29 双视图定稿）**:回测 bars 一律 `bars="lake"`
   （业务层现场装配**双视图**:`open/high/low/close`=后复权做信号与指标、`raw_open/raw_high/raw_low/raw_close`
   （+别名 `close_raw`）=原始价做撮合/涨跌停/手数/资金，无 f_end 缩放；预热起点写 `CONFIG["bars_start"]`,
   衍生列走 `CONFIG["fin_sql"]` 视图 SQL,挂载与事件表新鲜度由 `apps\strategy\dblink.py` 守门）;
   `"lake2"` 为等价历史别名;**除权除息会计层默认开启**（消费 `D:\A-data\fact\xdxr\`,`--no-xdxr` 关闭）;
   分钟级用 `bars_intraday="lake[:5min|:15min|:30min]"`（缺省 5min,2009-01-05 起）。
   **`bars="kline"` / 冻结库 `ducklake_bt` 已退役**（2026-09-29,fail fast）;快照机制退役,
   旧 pe_gap 快照链路仅存档。事件表过期会在消费时报错并给出重建命令,**禁止绕过水位检查**。

9. **多标的组合的仓位口径（2026-10-11 实测 / 2026-10-19 更新）**:引擎缺省买入 = 「**可用现金 × pct_per_position**」
   **逐笔顺序扣减** ⇒ K 只组合权重**几何递减**,实测 8 只组合 top1 权重 **0.80**（≈单资产）,且结果对买入顺序
   （`prio`）从 **−12% 摆到 +107%** —— **不能用它表达等权组合**。
   ✅ **正解 = `weight` 协议（契约 v6，2026-10-19）**:信号 SQL 直接输出 `weight` 列 = **目标权重**（占权益）,
   引擎按「权益×weight − 该标的已有市值」补买 ⇒ K 只等权直接写 `1/K`。实测 5 只各 `0.2` ⇒ 每只成交
   **20%±2%**、顺序敏感性 **8.76% → 1.29%**。⚠️ 旧方案 `qty` 协议（显式股数）仍可用但要自己估 NAV,
   **优先 `weight`**;`weight ∉ [0,1]` 与「目标已满足」都**拒单**（不静默退回 0.95）。
   另有 **manage 目标仓位原语**（`buy/target_qty/target_value/target_weight`，契约 v5，§8.4）。 🔴 **加密域（契约 v7）**:`weight` 已落地加密引擎(`weight`=名义额/权益),另两个可选列 `leverage`/`close_frac`;加密 manage 用 `target_weight/target_notional/reduce/exit_scale`(**整数 qty 对 BTC 级价位不可用**)。正本 → `docs\策略层契约.md` §2.5
10. **池成员过滤只能作用在候选,不能作用在信号序列**:若 `src` 就按 `in_universe` 过滤,标的**掉出池后行整体消失**
   ⇒ runner 的 lag 边沿看不到 1→0 ⇒ **卖出决策永不产生** ⇒ 僵尸持仓占满 `max_positions`
   （实测:8 槽位被 6 只僵尸占死、138 次「仓位已满」、目标集与实持交集掉到 2/8,得出 +36% 的假结果）。
   正解:`src` = 全物化码,**只有候选 CTE 才要求 `in_universe`**（卖出侧也不看成分）。
   **判据（回归 `tests\test_etf_source.py` E5）**:信号行数 == bars 行数、非成分日仍在序列里、
   掉出池留下 1→0 卖出边沿。2026-10-11 同批修复 4 个策略（`b2_lowvol` 是**实质修复**：
   A 池 +80.66% → **+72.44%**，B/C 逐位不变；台账见 `NOTES.md` §六.3）。
11. **长文件改动一律用 `edit`（定点替换）,禁止 read→write 回写**:`read` 的返回**可能被截断**
   （实测 834 行的 `pipeline.py` 只回 781 行）⇒ 拼回去 `write` 会**静默截断文件**。
   判据:`lines.length == totalLines` 才允许整文件重写。
 12. 🔴 **引擎没有 `stop_loss`/`take_profit` 列**:信号 SQL 写 `… AS stop_loss` 会被**静默丢弃**
    （实测某策略的 15% 硬止损**从未生效**）;止损止盈一律在 `manage()` 或信号状态机里实现。
    2026-10-27 起写入侧会点名告警并落 `run.json.extra_cols`;引擎侧带该列 ⇒ `rc=2`。正本 → `docs\策略层契约.md` §9.3

## 1. 命令面(loop 研发循环)

```bat
:: 工作目录一律 E:\A-data\apps(python -m strategy 的 import 语义)
python -m strategy loop init    --work <dir> --name <n> [--baseline-id ID] [--json]
python -m strategy loop status  --work <dir> [--json]
python -m strategy loop resume  --work <dir> [--json]
python -m strategy loop step    --work <dir> <step> [--payload JSON | --payload-file F] [--ttl MIN] [--json]
python -m strategy loop iterate --work <dir> [--json]     :: 审阅B 回应后开下一轮(round+1)
python -m strategy loop review  --work <dir> --action confirm|rewrite|reject [--note TEXT] [--json]
python -m strategy loop journal --work <dir> [--since-seq N] [--json]
```

- 线性步序 `hypothesis →[审阅A]→ code → backtest → feedback → conclusion →[审阅B]→ done|iterate`
  (`STEPS` 正本 `loop.py:38`;审阅A 由 hypothesis 步产出、审阅B 由 conclusion 步产出);
  `loop step backtest` 自动接管管线(**close 模式 + defer0**,与终跑五件套不同,见 backtest-cli)。
- 卡住处置:`loop status` 看停在哪步 → `loop resume` 续跑 → `loop review` 回应审阅门 →
  审阅B 回应后 `loop iterate` 开下一轮(round+1) → `loop journal` 回放全部事件(决策依据可审计)。

## 2. 任务路由(做什么 → 读哪份)

| 任务 | 读 |
|:--|:--|
| 新策略从零到回测(七步工作流) | references\策略开发循环.md §2 |
| 写策略信号(单条件/滞回状态机/事件驱动形态库) | references\策略开发循环.md §3 |
| 策略文件契约(CONFIG/REQUIRES)与 ctx API 速查 | references\策略开发循环.md §4 |
| **契约速查**(CONFIG 全键/signals·decide·manage 契约/ctx 原语表/口径正本索引) | references\契约速查.md |
| 审阅门语义/回测步口径/卡住处置 | references\策略开发循环.md §1 |
| 策略性能与刀锋纪律 / **六道闸上线体检**（`python -m strategy gates --strategy F`，缺闸/空实测/机械判据都红） | 性能 → references\策略开发循环.md §5；**闸 0~6 判据与台账格式 → `apps\strategy\gates.py` 头部 + `.agents\docs\因子系统.md` §18** |
| **仓位表达**（`weight` 目标权重 / `qty` / `frac` 三者怎么选） | references\契约速查.md §仓位协议 |
| **模拟盘**（逐日推进 + 真实账户；`python -m strategy paper --dir <账户目录>`） | references\契约速查.md §模拟盘 |
| 回测怎么跑/复现/产物解读/数据源 | 技能 **backtest-cli** |
| 股票池(pool:/csv: 与区间语义) | 技能 **pool-cli** |
| 行情/指标/财务数据本身 | 技能 **data-cli** |

## 3. 改本域代码时(维护策略层)

- 退出码映射 `BadArgs→2 / StrategyError→1 / 兜底→3`,envelope 照抄 `apps\strategy\cli.py`
  的 `_ok()/_err()` 不改 schema;**口径变更(费用/舍入/撮合规则)必须走 `crates\sim_core`**
  (sim_train_rs 与 strategy_rs 共用,防口径分裂),两侧 golden 互验后才能动引擎;改完四环必过。
- 任何策略层代码改动后:跑 `apps\strategy\tests\run_all.py`(总入口,**22 套件**（例数以 run_all 实跑汇总为准;
  2026-10-10 起含 etf_source / etf_factor_parity）;
  退出码 0/1 可直接作门禁)。
  ⚠ 2026-10-01 起才有总入口 —— 此前只跑 `run_tests.py`(26 例),另四个文件长期无人跑,
  `test_manage.py` 曾有 1 个 FAIL(拒单剪枝时间键与 merge 判据分裂 → pruned 静默为 0)未被发现。
  改了管线**必做
  重放对拍** —— 同一 decisions parquet + 同引擎参数重放 `strategy.exe backtest` 必须
  **逐位复现** perf(实现正本 `apps\strategy\pipeline.py`;改完参数组装先自查再交付)。
- `apps\strategy` 是**独立本地仓**(主仓 ignore、永不推送);提交带
  `git -c safe.directory=...`(exFAT 不记录所有权)。
