---
name: research-lab
description: 'A-data 研究工场（假说产能流水线）驱动手册(E:\A-data)：加密面板 → agent 提假说与因子实现 → 自家口径评价 → OOS 守门 + 三判定淘汰 → 报告；默认原生栈（OpenCode 免费模型直驱，去 Docker/LiteLLM，OOS 守门堵过拟合），Docker/RD-Agent 为回退栈；后端自报读数不进结论。Use when 用户说"跑一轮研究工场/生成新因子假说/让 AI 想因子/接力跑几轮/看候选因子/研究工场报告/对拍账本/RD-Agent 怎么接/研究工场报错/OOS 守门/原生栈"，或提到 apps\research_lab\cli.py、研究工场、llm_calls.jsonl、crypto_runner、eval_core、oos_gate、native_driver、adata-rdagent 镜像、两条赛道/oracle 绑定/时序多空/ts_oracle 时使用。⚠️ 加密行情日更走 crypto-cli；回测 verdict 走 backtest-cli；因子库走 alpha-cli。'
---

# 研究工场（research-lab）

> 正本 `.agents\docs\研究工场.md`；代码 `E:\A-data\apps\research_lab\`（用法其 `README.md`）；
> 过程数据落 `工作区\研究工场\`（`_panel\` / `_panel_h5\` / `runs\<YYYYMMDD-HHMMSS>\`），**仓库本体只放代码**。
> 一句话定位：**这是「假说产能」，不是「alpha 机器」** —— 它负责更快地想出可检验的想法并把它们跑出来，
> **合格与否由自家判据判定**，不由后端自报。

## 1. 四条铁律

1. **后端自报读数不进结论**。RD-Agent 的 qlib 回测读数一律**丢弃**；唯一有效读数 =
   `apps\research_lab\crypto_runner.py::evaluate_factor()` 算出来的那些键。
2. **不得自签结论/上线**。报告只给「淘汰 / 观察 / 候选」三档；候选仍须走
   `策略研发方法论.md` §7 六级阶梯 + §8.1 上线六条，且**人显式确认**（Agent 不得自签上线）。
3. **不写生产台账、不改策略库、不进候选池**。研究工场只产出 `工作区\研究工场\runs\` 下的文件。
4. **成本只认自家账本** `llm_calls.jsonl`（litellm 无该模型价目表，`Cost calculation failed` 是常态）。

## 2. 命令（宿主 `E:\A-data\.venv\Scripts\python.exe`；`%PY%`）

| 命令 | 做什么 | 判据 / 说明 |
|:--|:--|:--|
| `%PY% apps\research_lab\cli.py doctor` | 查镜像 `adata-rdagent:1.0.0` + 密钥文件 + 面板 | 缺镜像 ⇒ 提示 `docker build`；缺密钥 ⇒ 指 `C:\Users/<user>\.dsh\storages\research-lab\opencode.env` |
| `… cli.py panel [--start --end --top]` | 从 `ducklake_crypto_v2` 造面板（parquet） | 三条断言：每日 ≤ top / close 非空 / close>0；默认 `2020-01-01..2026-10-31`、top 60 |
| `… cli.py h5` | parquet → 容器内 `daily_pv.h5` | 断言 MultiIndex 层级 `[instrument, datetime]`、写后读回行数/列名一致 |
| `… cli.py selftest` | 评价器自检（四条可红判据） | 方向 / 随机 / 5 键+`name="0"` / **对齐不变性 ≤1e-9** |
| `… cli.py run --loops N [--ignore-memory]` | 端到端一轮（内存闸 → 起 shim → selftest → `rdagent fin_factor` → 收账本 → parity） | **>5min，必须后台跑**；日志 `工作区\研究工场\_asset_run.log` |
| `… cli.py report [--run D]` | 由账本生成 `报告.md`（三判定 + 淘汰理由 + 源码） | 只读三份事实，不重算 |
| `… cli.py parity [--run D]` | **对拍**：用 `result.h5` 重算，比账本 6 个键 | `--tol 1e-9`；`checked==0` 也判失败 |

- 退出码按 CLI 规范：0 成功 / 1 业务失败 / 2 参数错 / 3 环境缺失（**内存超红线也返回 3，fail-closed**）。
- **顺序**：`panel` → `h5` → `selftest` → `run` → `report` + `parity`。缺任一步下游会判红。
- 🔴 **`run` 起手有内存闸**：先跑 `scripts\v2\内存守卫.py --check`，占用超 85% 直接拒绝启动
  （`--ignore-memory` 或 `ADATA_RESEARCH_LAB_IGNORE_MEMORY=1` 才硬跑，留痕用别当默认）；
  落在生产日更窗口（`PROD_WINDOWS` = 08:25~08:55 / 11:10~11:25 / 15:10~15:25）只 WARN。
  理由 = 2026-11-18 实测事故：研究容器把内存顶到 **94.8%**，生产 `crypto-batch` 被自己的内存守卫
  拒启动、11:15 重试被饿死（rc=3）。**研究侧容器和日更抢同一台机器，闸必须由研究侧自己设。**

## 3. 契约（改任何一环前先读）

| 契约 | 内容 | 违反后果 |
|:--|:--|:--|
| 面板 h5 | `daily_pv.h5` / `daily_pv_debug.h5` 两名字**都要指全量**，`MultiIndex(instrument, datetime)`，列 `$open/$high/$low/$close/$volume/$amount/$factor/$trades/$taker_buy_ratio/$funding_sum/$funding_n` | debug 面板若是子集 ⇒ dev 窗口整段 NaN（2026-11-18 踩过） |
| `exp.result` | 必须是 `pd.Series(..., name="0")`，且含 5 键：`IC` / `1day.excess_return_with_cost.annualized_return` / `...max_drawdown` / `1day.excess_return_without_cost.annualized_return` / `...max_drawdown` | 缺 `name` ⇒ `KeyError: 'Current Result'`；缺 without_cost ⇒ `UndefinedError` |
| IC 算法 | **标签对齐**：`concat(join="inner").dropna()` → `rank().corr()` | 用 `np.corrcoef` 按位置对齐会**静默给出假 IC**（实测 0.0452 → −0.0009） |
| embedding | `OCGoAPIBackend.hash_embed`（512 维哈希向量，**非语义**，已知降级） | OpenCode Go 无 `/v1/embeddings`；不覆盖就 400 |
| 网关 | `llm_shim.py` 必带 `User-Agent` + `x-opencode-session` | 裸打 400 `missing x-opencode-session`；**不带 UA 上游会劣化输出** |

## 4. 判据（报告三判定，`report.py`）

- 常量：`IC_MIN=0.02`、`IC_T_MIN=3.0`、`MIN_DAYS=250`、`MIN_COV=0.9`、`OOS_IC_MIN=0.015`。
- **淘汰**：|IC|<0.02 或 IC_t<3 或 days<250 或 cov<0.9。
- **观察**：过门槛但 OOS 翻号，或 h5 净年化 ≤ 0。
- **候选**：过门槛 + OOS 同号（|IC|≥0.015）+ **h5 净年化>0**。
- ⚠️ **h1（每日换手）几乎必被成本吃掉**：5bp taker ⇒ 每日换手 ≈18%/年成本；给读数时**必须同时给 h1/h5 与毛/净**。
- 停手：**连续 3 轮 0 产出即停**（判据 J5），不许无限刷成本。

## 5. 成本与耗时（实测基线，2026-11-18）

- 一轮 ≈ **11 分钟**（Loop0: 假设→编码 7~8min → running ~1min → feedback）；`--loops 2` ≈ 22 分钟。
- 一次 `--loops 2`：50 次调用 / prompt 153,025 / completion 70,481（reasoning 56,823）/ allowance 0.0596 / **list_cost $0.0993**。
- 模型 `openai/deepseek-v4.1-flash`（OpenCode Go 订阅，非 pay-as-you-go）；**不用 DeepSeek 官方 key**。

## 6. 排障

| 症状 | 原因 / 处置 |
|:--|:--|
| `Missing x-opencode-session` | shim 没起或端口不通（`doctor` 查 8791） |
| `Model gpt-4-turbo isn't included in OpenCode Go` | 缺 `CHAT_MODEL`/`EMBEDDING_MODEL` 环境变量 |
| `KeyError: 'Current Result'` / `'SOTA Result'` | `evaluate_factor()`/`baseline_metrics()` 返回的 Series 没 `name="0"` |
| `UndefinedError ... .loc[[...]]` | 缺 `without_cost` 两键 |
| `dev days=0 / IC=nan` | debug 面板不是全量（见 §3 第一条） |
| `dev 有数但 IC 全 ≈0` | 有人把 `_stats` 改回 `np.corrcoef`（跑 `selftest` 的对齐用例即红） |
| `pandarallel ... ExpandingGroupby` | 镜像里 pandas 被升到 3.x（钉 `pandas==2.2.3`） |
| `timeout: failed to run command 'python'` | 容器里 `/usr/bin/python` 没链上（Dockerfile 已处理） |
| `No such option: --step_n` | rdagent 是 Typer，下划线自动转连字符 ⇒ `--step-n` |

## 7. 与既有体系的关系

- **面板来源** = `ducklake_crypto_v2`（`kline` 1d / `daily_universe` / `funding`）⇒ 行情口径走 `crypto-cli`。
- **候选因子** 若要进因子库：按 `因子系统.md` §7 抄成 DSL 追加 `alpha\zoo\<zoo>.jsonl` → `alpha check --smoke` → golden → `alpha bench --strict`（**加密域当前不受 alpha 引擎支持**，`alpha.rs:1236`）。
- **候选策略** 走 `strategy-dev` + `backtest-cli`（`strategy backtest --market crypto` + `verdict`）。
- **RD-Agent 可替换**：`QLIB_FACTOR_SCEN / RUNNER / SUMMARIZER` 三个环境变量即换后端；换后端**不需要改面板与判据**。

## 8. 🔴 原生栈（2026-11-23 起，默认推荐；上文 §2~§7 为 Docker 回退栈）

- **一句话**：认知层换成 OpenCode 免费模型（agent 自循环写因子），去掉 Docker + LiteLLM + shim；
  评价口径逐字不变（`eval_core.py` 复刻 `crypto_runner`），事件流 step_finish 直接记账。**默认后端 = 原生栈。**
- 🔴 **原生栈内部：缺省入口 = `rd_loop.py`（RD-Agent 骨架，`--engine rd`，2026-11-27 老板令）**；
  `narrow_loop.py`（`--engine narrow`）**降为库/次级入口**（`rd_loop` 仍调它的 `_call`/`evaluate`/闸），
  `serve|legacy`（`native_driver.py`）为**非默认入口·遗留**，`ts\`（时序栈）**已于 2026-12-03 解冻**（在役）。
  判据 = `tests/test_rd_default_entry.py`（11 例，E6 = cli 缺省面板按引擎取 liq20）+ 门禁「研究工场域」**F20**；若 `--engine` 缺省被改回 narrow、或 cli 把 rd 的缺省面板覆盖成 `_panel_4h_92`，F20 立刻变红。
- 🔴 **评分口径（2026-11-28 老板点3，取代旧九闸）= `scorecard.py` 三闸 + 三模板 + 10% 持仓**：
  `--template {long,short,ls}`（**缺省 `ls`**）/ 方向由训练段 RankIC 符号定 / 每腿 `max(3, round(5%×当日可交易只数))`（纯多纯空 10%）/
  按 IC 半衰期换仓（无滞回带，算不出退 12 根）/ **三闸 `RankIC>0.03 · ICIR(逐bar)>0.2 · 年化>0`**
  （老板 m02675 去掉夏普/半衰期闸；两者降为**参考线 1.0 / 6 根**，仍进评分与报表、不判闸）；
  🔴 **年化闸口径 = net（收支都算）**：老板新方向就是挣资金费，用「资金费只当成本」会让该路线结构上过不了闸；
  报表同时给「判据夏普(扣资金费)」一列作对照 ⇒ 判断是 alpha 还是收租**必须看这一列**。回滚口 `scorecard.GATE_ANN_BASIS="gate"`。
  半衰期算不出仍记 `hl_fallback`（按兜底 12 根记账，只作信息位）。判据 = `tests/test_gate_funding.py`（17）+ F22。
  **回撤/胜率/盈亏比/超额一律不作判据**（老板明令取消）。SOTA 只收全过闸者，反馈按 near-miss 量化对比。
  🔴 **归因必须回灌**（m02675）：`Trace.render_all()` 与 `render_last()` 都要渲染
  `Attribution(逻辑漏洞/数据问题/过拟合迹象) / Experiment notes / Quant vs SOTA / Hypothesis verdict`
  （条件渲染，legacy prompt 逐字不变）；只改一处 = 半条链 ⇒ `test_rd_scorecard_wiring.py` **W11** 会红。
  缺省面板 = `_panel_4h_liq20`（流动性闸门 `is_tradable AND qv_20d>20M`，逐日 49~193 只、19 数据列）；
  训练窗 T = 2023-01-01~2026-10-31（**取消验证段**，P 段 2022 只作压测；O 与 T 重叠、只作报告）。
  **旧九闸一字未删**，走 `--legacy-gates` 回退（老 run 逐位可比）；`--long-factor`（做法 B）只在该模式下合法。
  判据 = `tests/test_scorecard.py`（39）+ `tests/test_rd_scorecard_wiring.py`（36，含 W10 方向口）+ 门禁 **F22**。
- **起手方向 / 种子（2026-11-28 老板令）**：`--direction "恐慌反转类：…"`（自由文本，只进「提假设」prompt，不排除机制、不读文件）
  与 `--no-seed`（= 给 rd_loop 传空的 `--seed`，**关掉缺省种子文件**；与 `--seed-file` 互斥）。空串 seed 走「跳过读文件」分支
  （`Path("")` 会解析成当前目录）。判据 = `test_rd_scorecard_wiring.py` 的 W10 四条（变异：`if self.direction:` → `if False:` 必红）。
- **新增 5 子命令**（旧 7 个保留回退）：
  | 命令 | 做什么 | 判据 |
  |:--|:--|:--|
  | `cli.py native-doctor` | 只读依赖体检（不花钱） | 本机无需 pytables/rdagent/容器 |
  | `cli.py native-parity` | 评价口径逐位对拍（可证伪） | evaluate_factor 全 22 键 + `_stats` 三窗口 max_abs_diff=0 |
  | `cli.py native-run --loops N --out D` | 原生多轮（>5min 后台跑） | agent 只看 dev 面板，OOS 由 driver 独占 |
  | `cli.py native-verify --run D --panel P` | 全窗口终验（含 OOS 守门） | 落 `verdicts.jsonl` |
  | `cli.py gate --run D` | OOS 守门判档汇总 | 全过=候选，G4(OOS 净年化>0)不过=淘汰 |
- **OOS 守门（`oos_gate.py::judge`，本次判据变严点）**：四门 G1 dev 统计 / G2 OOS 有样本 / G3 OOS IC 同号 /
  **G4 OOS 扣成本净年化>0（不过直接淘汰）**；阈值 `IC_MIN=0.02 / IC_T_MIN=3.0 / MIN_COV=0.9 / OOS_NET_ANN_MIN=0.0`。
  根因 = L1 实测 agent 拿 dev 当测试集反复挑权重 ⇒ dev 漂亮但 OOS 净年化 −50%/−44%（过拟合铁证）。
- **信息隔离**：driver 只把 dev 面板（2021-2024）写进 agent 目录，全窗口面板由 driver 独占供终验，agent 看不到 OOS。
- **关键约束**：`eval_core` 输出 key 必须与 `oos_gate.judge` 读取 key 逐字一致
  （`IC_t(dev)/cov(dev)/cov(oos)/IC(oos)/LS_net_ann(oos,h5)`），否则守门静默全弃权；门禁 F9 守此对齐。
- 正本 §12.5 记真跑暴露的 NameError/fail-open 两类 bug 与 fail-closed 加固；§12.6 列未验证项（Go 端点质量对照 / serve 长程 / 多种子稳健性）。
- 正本 §13 = 2026-11-23 原生栈实跑九缺陷升级（超时不毁整批 / 候选去重 / 盲评 / 三腿自证 / oracle key 校验等）。

## 9. 🔴 两条赛道不要混 oracle（2026-11-23 血泪，触发本 skill 必读）

> §1~§8 描述的都是**横截面 1h 栈**。研究工场另有一条**时序多空栈**，两套评价口径 / 面板 / oracle / 判据**完全正交，绝不互用**。

| | 横截面 1h（本 skill 默认） | 时序多空 |
|:--|:--|:--|
| 代码 | `apps\research_lab\`（正式资产，主目录） | `apps\research_lab\ts\`（正式资产，独立子目录；2026-11-23 老板拍板扶正归位，零耦合） |
| oracle | `_oracle.py` | `ts\ts_oracle.py` |
| METRICS key | `IC/ICIR/net_ann/mdd/days/coverage` | `TS_*`（含 `TS_net_ann`/`TS_fund_ann` 等资金费净口径键） |
| 面板 | `_panel\daily_pv.parquet` | 工作区 `_panel2\daily_pv.parquet`（1h / 280 标的） |
| 产物 | `工作区\研究工场\runs\` | `工作区\研究工场_时序栈\runs\`（**都不进 apps**） |
| 评价 / 守门 | `eval_core`+`oos_gate`（IC 四门） | `ts_core_eval`+`ts_gate`（净年化 / MAE / 费用 / 回撤改善四门；**G4 用含资金费的 `{seg}_net_ann`**） |
| cli | `native-run` / `native-verify` / `gate` | `ts-native-run` / `ts-native-verify` / `ts-gate` / `ts-native-doctor` / `ts-native-selftest` |

> **骨架与 API（2026-12-04 起）**：两条赛道共用 **`rd_loop.py`（RD-Agent / IDH 骨架）**：
> `--evaluator xs`（缺省，横截面，行为逐位不变）/ `--evaluator ts`（时序，`ts/ts_evaluator.py`）。
> LLM 一律走**本地 API**（`narrow_loop._call` → `model_picker` → `ADATA_LLM_BASE`）；
> OpenCode（`ts-native-run` / `--engine serve|legacy`）**只作显式回退、非默认**。
> 跑法：`cli.py native-run --engine rd --evaluator ts --rounds 3`。
> 时序换皮 = sha 相同 + 逐标的信号相关 ≥0.90 ⇒ 标 `dup_like`，**只报不判**。
>
> **ts 侧现行口径（2026-12-04 W9，D1~D12 修补后）**：
> ① **单因子墙钟** `--ts-task-timeout`（缺省 600 s，env `ADATA_TS_TASK_TIMEOUT`）——
> 因子在**独立进程**（`ts/ts_task_runner.py`）跑、到点 kill，超时该因子记 failed、不重试、整批继续；
> ② **无 SOTA 也会落终验账**：dev 全灭时对最好因子跑全窗口，记 `partial=true / reason="no SOTA" /
> verdict="partial"`（不进 SOTA/不进库/**不计入** 候选·观察·淘汰 计数）；
> ③ **两版任务模板**：本地 API（无工具）缺省 `TASK_TMPL_TS_NOTOOLS`（**不要求模型自验**）；
> OpenCode 回退通道仍用 `TASK_TMPL_TS`（含 `ts_oracle.py` 自验段）；
> ④ **缺省值**：ts 的面板=1h `_panel2`、种子=空（内置种子是横截面口径）、
> out-dir=`工作区\研究工场_时序栈\runs\rd-ts-*`、code 预算=24000（xs 仍 16000）；
> ⑤ `state.json` 记 `evaluator` + `dev_rows/rows_full`；`--resume` 省略 `--evaluator` 时按 state 恢复，
> 赛道不一致 ⇒ `EvaluatorMismatch` rc=3。
> ⑥ **记账口径（2026-12-04 W11）**：ts 的逐轮汇总行说「dev判据」（xs 仍是「七闸」）；
> `summary.scorecard` 在 ts run 里是 **ts 口径**（evaluator=ts / dev 窗 / G1~G4 / 墙钟 / 预算），
> 不再出现 RankIC/ICIR/2026-10-31；**每轮完整 prompt 落 `prompts/r{N}.txt`**（失败轮也写）
> + `prompts/index.jsonl`（bytes/status），`ADATA_RD_PROMPTS=0` 可关。
> ⑦ `ts-gate --run <rd run>` 可用；**partial 不计入** 候选/观察/淘汰（只认那三个 verdict 值）。
> ⑧ **反馈是「迭代优先」（2026-12-04 W13）**：默认让模型在**上一轮/SOTA 上做一处改进**（`parent=last|sota`），
> 只有 `stall>=3` 或本轮 sha 重复/`dup_like`(ρ≥0.90) 才**必须换经济机制**；有 SOTA 时反馈会带 SOTA 机制+源码。
> 别再写「每轮必须换机制」——那会压制迭代（W12 实测 6 轮 6 族、0 次改进）。
> ⑨ **反馈基准与历史记全（2026-12-04 W15，F1/F2）**：反馈的「上轮」段贴的是**上一轮 best**
> （旧实现 `history[-2]` 贴的是**本轮倒数第二个**因子）；**best 不再用 `TS_score` 排序**
> （dev 全灭时它恒 −1000 ⇒ 等于取第一个），改 `BEST_RULE`：0 成交垫底 → `dev_pass` → `pass_seg`
> → `net_ann` → `ann` → `mae95`；**同轮全部因子的 9 项读数进下一轮 trace**（`best.group`）。
> xs 路径逐字冻结。判据 = `tests\test_ts_migration_fixes.py`（W15 段 16 条）、`test_ts_evaluator.py`、xs 133 例。
> ⑩ **stall 口径（2026-12-04 W17）**：无 SOTA 阶段，「本轮 best 的 `BEST_RULE` 键**严格优于历史最好**」也算没停滞
> （`stall=0`）⇒ 不再「第 4 轮起永久换族」。只改反馈档位，不动四门；xs 不变。
> 另：24 个因子全亏的归因是**单位换手 alpha 只有成本的 37%**（毛腿中位 +25.1% / 费用 90.4%，
> `corr(换手,毛腿)=0.969` ⇒ 降频救不了），不是方向反了。
> ⑪ **H2/H3 已验（2026-12-06 W18）**：**22/24 是 long-beta**（涨日赚、跌日亏）⇒ 毛腿不是 alpha；
> `score` 1h 自相关**中位 0.900** ⇒ 信号活得过 1 小时。降频（k=24/48）净改善 +31.6pp 但 **22/24 仍负** ⇒
> **优先换信号（要求「涨段/跌段双正」），降频并行不单独交付**。
> ⚠️ 毛腿必须用 `bt_lev(cost=0)` 精确算；`TS_ann + TS_fee_drag` 近似会错到 300pp、13/24 符号翻转。
> 段毛腿用**简单收益年化**（复利会被单腿 `log1p(-0.9999)` 顶到假天花板）。
> ⑫ **「双正」已做成优先目标（2026-12-07 W19）**：新增 `TS_gross_up/dn`（同池等权自然日涨跌切段的零成本毛收益
> 简单年化，**只报不判**，与 W18 对拍 24/24、|Δ|≤3.6e-15）；模板/反馈/契约都写「涨段跌段都为正」。
> 8 轮实测：**双正 2/24 · long-beta 14/24（58%，W15 是 92%）· short-beta 4 · 双负 4** ——
> 目标有效但**双正≠合格**（2 个双正都「双正净负」，费用吃掉）；**过 dev 门的 2 个反而都是 long-beta**。
> ⚠️ 已知缺陷：`decision` 用 `best.metric > sota_m`，`TS_score` 在 dev 全过时仍 −1000 ⇒ **过门也刷不了 SOTA**。
> ⚠️ 令牌 vs 长跑批：带 `--run` 令牌跑到 R3 会被日更链 preempt；`--resume` 的 `[N/8]` 会计数多跑（需人工停在 8 轮）。
> ⑬ **SOTA 判定改用 `BEST_RULE` 键 + 目标收紧为「双正且盖费」（2026-12-07 W20）**：
> ts 的 `decision` 不再看 `best.metric > sota_m`（`TS_score` 在 dev 全过时仍 −1000 ⇒ 恒 False），
> 改 `dev_pass and not dup_of and (无 SOTA or best_key(best) > best_key(sota))`（`_best_key` 与选 best 同一把尺子）；
> 🔴 **换皮因子仍不许刷 SOTA**（★1 既有硬规则，没放宽）。目标从「双正」升为「**双正 且 `TS_gross_all ≥ TS_fee_drag`**」：
> `TS_gross_all` = 全期零成本毛收益简单年化（分母=全部 dev bar，**不是** `up+dn` 相加，那两个分母不同），
> 与 `TS_fee_drag` 同为「每净值每年」可直减 ⇒ `余量`；反馈每轮直给 `毛腿合计/费用/余量` + 四档判定。只报不判。
> 8 轮实测（`rd-ts-20261207-133027`，8/8 ok、**不带令牌**故无 preempt）：**SOTA 0 次**（24/24 `pass_seg=0`）、
> **双正且盖费 0**（双正 3 个全被费用吃光；余量≥0 的 4 个全是 short-beta）、**双正 3 / long-beta 8(33%) / short-beta 12(50%)**。
> ⇒ 「双正」单独会诱导 short-beta 反向暴露；下一步该压「双正 + 低换手」同时成立，而不是只追段毛腿。
> ⑭ **4h 面板 + 基线（2026-12-07 W21，第一段）**：`工作区\研究工场_4h面板_20261207\daily_pv_4h.parquet`
> （1,896,737 行 × 40 列 / 280 只 / 同 1h 的 38 列 + `$funding_sum`/`$funding_period_h`）。口径：OHLCV 取**源侧 4h**；
> metrics 取**桶内最后一个 5m**（taker 均值）；**资金费按桶内求和**（池里有标的被切成 1h/2h 结算，4h 桶内可达 4 次，
> 按周期折算会少收 4 倍）。🔴 `ts_core_eval.BARS_YEAR` 已从硬编码 8760 改成「环境变量 + 按实际面板自愈」
> （`TsEvaluator._apply_bars_year`）——换频率不这么干，年化/费用/夏普会**静默放大 4 倍**。
> 24 个 W20 因子搬到 4h：**费用中位 0.6464→0.1794（−72.2%）、MAE 0.1062→0.2030（1.91×）、毛腿 0.1567→0.0955（−39%）、
> 余量≥0 4/24→9/24**，但 `pass_seg=3` 仍 0/24。**`MAE_GATE(4h)` 建议 0.20（未落，等老板拍板）**。
> 🔴 语义纠正：`MAX_HOLD=10` = **同时最多 10 仓**（不是持有 10 根）；真正随频率变的是 `REBAL_BARS=24`（4h = 96h）。
> ⑮ **`MAE_GATE` 按频率分档（2026-12-07 W22，老板拍板 4h=0.20）**：单一定义处 = `ts_core_eval.MAE_GATE_BY_FREQ
> = {"1h": 0.10, "4h": 0.20}`（表外频率回落 0.10），取用一律 `T.mae_gate()`，`ADATA_TS_MAE_GATE` 可临时覆盖。
> **模块级 `MAE_GATE` 常量已删**（它随 import 顺序在 0.10/0.20 漂移 = 第二个真相）；`TS_mae_gate` 进白名单 ⇒ 每轮账里有门值。
> 回滚：把 4h 项改回 0.10（或 env 覆盖）再跑 `tests\test_ts_migration_fixes.py`。
> 4h 8 轮（`rd-ts-20261207-190101`，8/8、57 min）：**dev_pass 0/24、SOTA 仍未设定**；`pass_seg` **0×23 / 1×1**（1h 是 0×24）；
> 净>0 **1/24**；**双正且盖费 2/24**（余量 +0.0007 / +0.3250）；最接近过门的 R7 因子 **G3 三条全过、只差 G1**。
> ⑯ **禁横截面静态检查（2026-12-07 W24，老板令「源码出现 groupby(level=1)+rank 即判废」）**：
> 模块 `ts\ts_cs_guard.py`（`check_source` / `check_file`），接线在 `TsEvaluator.probe()`（code 阶段，命中给它 3 次自愈）
> 与 `run()`（兜底）；判废 ⇒ `ok=False`、**不评价、不进 SOTA/因子库/判档**，`rounds.jsonl` 只在该因子记 `cs_violation`。
> 口径：面板 index `(instrument, datetime)` ⇒ `groupby(level=1/-1/"datetime"/变量/[1])` = **同一时刻跨标的**，
> 其后接 rank/transform/agg **全算**；`unstack("instrument").rank(axis=1)` / `pivot` 宽表上的 groupby /
> `pd.Grouper(level="datetime")` 也算。**合法（不误伤）**：`groupby(level=0/"instrument")` + `rolling(...).rank(pct=True)`、
> `rolling.apply` 里的 `pd.Series(w).rank()`、`shift`、`$*_pct` 列。⚠️ **别一刀切** `unstack().rank(axis=1)` ——
> 缺省 `unstack()` 拆的是 datetime ⇒ 行=标的，那种是「逐标的跨时排序」= 合法（任务书那句是按 xs 布局写的）。
> 实测：W22 的 24 个文件扫出**正好 5 个**（漏报 0 / 误报 0）；模板/契约/plan 三处都写进了禁止清单 + 改法。
> 抓不到：`scipy.rankdata`、numpy `argsort` 自造秩、`getattr(x,"rank")()`、cast 到别的容器、lambda 体内的 groupby。
> 8 轮（`rd-ts-20261207-212444`，8/8、56.3 min、不带令牌）：**CS 拦截 0 次**、独立复扫 24 个产出 **0/24 违规**
> ⇒「0 个 CS 进入判档」是构造性满足；**dev_pass 仍 0/24、SOTA 仍未设定**，`pass_seg` **0×23 / 1×1**；
> 净年化>0 **10/24**（W22 1/24）、双正且盖费 **2/24**、余量≥0 **13/24**；费用中位 **0.2135→0.0807（−62%）**、
> MAE 中位 0.2106→**0.2734（+30%）**、**G3 三条全过 1→0**（W22 唯一那个正是 CS 违规因子）。
> ⚠️ 两批因子不同 ⇒ 费用下降含「样本不同」成分，别全记在去 CS 头上。
> ⚠️ 回退栈 `ts_native_driver`（OpenCode）**未接**这个检查，用回退栈时 CS 因子会照样判档。
> ⑰ **「持有中位 ≤8 根」优先目标 + 强平点名（2026-12-08 W26）**：`ts_evaluator.HOLD_TARGET/HOLD_GOAL`
> 单一定义，注入模板/`contract()`/`rules_block()`(plan) 三处；反馈直给 `hold_text()`（差几根）+ `mae_text()`（超/余多少）。
> **不是闸**（`dev_gates` 里没有 hold）。冲突规则写死：先按短持有重构、再回双正、两步不成换机制。
> 强平点名 `liq_details()`（与 `bt_lev` 同口径：slot=(W×LEV)×ret、liq = slot ≤ −1/MAX_HOLD）⇒ 反馈给
> 「标的/时点/方向/单根亏损/该 bar 收益」，并进 `rounds.jsonl`。
> 8 轮（`rd-ts-20261208-093737`，21 因子、78.4 min）：**持有 ≤8 根 21/21（中位 3 根）**、**MAE 中位 0.0874（21/21 过）**
> —— 假设成立；**但费用中位 0.600、过门 2/21**（换手 1,499 vs W24 202）⇒ **费用成了新墙**；`dev_pass` 0/21、SOTA 仍未设定；
> **11/21 因子出现强平（10/11 空头）**。
> ⚠️ **「6~8 根甜区」已被 W27 推翻**（见 ⑰b）：那批份额 0.69，H=8 时 fee≈0.302 正好擦线。
> ⑰b **W27 持有期受控扫描（2026-12-08，只读合成口径）**：合成换手机器 `fee = 3.504/H`（全换手，20 档误差 ≤0.2%，
> 含 LEV=2；**「2190/H×2×4bp」的估算漏了杠杆，差 99.7%**）、半换手 `1.752/H`。
> 交集：全换手 **[12,14~16]**、半换手 **[7,12]**；按三批份额（W21 0.42 / W24 0.58 / W26 0.69）折算 **H∈[8,12]**。
> 🔴 **第三道墙 `dd_ratio`**：合成机器 80 个点全档 **0.955~1.343**，没有一个 ≥1.6 ⇒「fee+MAE 可兼得」≠「G3 可过」。
> ⇒ 目标形态改成「**年换手 ≤700**（与份额无关）+ 持有 9~12 根（代理）+ 反馈必给 dd」。**合成读数不是策略结论**。
> ⑱ **「年换手 ≤700 + 持有 9~12 根」替换「持有 ≤8 根」+ 反馈五数（2026-12-08 W28）**：
> `ts_evaluator.TURNOVER_TARGET=700` / `HOLD_LO,HOLD_HI=9,12` / `TURNOVER_GOAL` **单一定义**，注入**四处**
> （两版模板 / `contract()` / `rules_block()`）；**W26 的 `HOLD_TARGET/HOLD_GOAL` 已删**。
> 优先级写死 **① 双正且盖费 > ② 换手 ≤700 > ③ 持有 9~12 根（②的代理），②与③冲突以②为准、①不可牺牲**。
> 反馈五行（`turnover_text`/`fee_text`/`dd_text`/`mae_text`/`hold_text`）**每条带差距**；`dd_text` 在 <1.6 时给
> 「因子 MDD vs 同 2× 敞口等权买入持有 + 要 ≤ 多少才够 1.6×」；`TS_dd_base` 进 `TS_MET_KEYS`。**都不是闸**。
> 8 轮（`rd-ts-20261208-115402`，24 因子、78.1 min、429=0、CS 拦截 0）：**换手 ≤700 15/24（62%，中位 482）**
> ⇒ 模型照做；**`fee` 15/24 · `MAE` 13/24 · `dd` 0/24（中位 0.99、最大 1.088）⇒ 三门同过 0/24**；
> **fee∧MAE 同过 5/24、持有 8~11 根**（W27 预测复现）。`dev_pass` 0/24、净>0 **0/24**、SOTA 仍未设定。
> ⇒ **堵点 = `dd_ratio`**：因子 MDD −87.8%~−100% vs 基准 −95.5%，要过 1.6 得 **MDD ≤59.7%**；
> 它**不吃换手**（48 根 dd 0.96 / 9 根 0.96 / 11 根 1.09）⇒ 下一批把 **MDD 目标**写进优先目标。
> 🔴 三批 69 因子合并秩相关：持有↔fee **−0.900**、持有↔MAE **+0.947**、**持有↔dd +0.161**（正交）
> ⇒ fee/MAE 是同一根轴的两端，**dd 必须单独打**（状态清仓 / 波动目标化仓位）。
> ⚠️ W24 曾有 **4/24 dd≥1.6（最高 4.41）** ⇒ 判据可达，是「成本最优」方向把因子都做成始终满仓。
> ⑲ **「控回撤 MDD ≤60%」+ **允许空仓/降敞口**（2026-12-08 W29，最后一次调目标）**：`MDD_TARGET=0.60` / `MDD_GOAL` 四处注入；**优先级写死：① 控回撤 与 ② 双正且盖费 并列第一、缺一不可；③ 换手 ≤700 > ④ 持有 9~12 根**；**①不是闸**。**允许 `exposure=0` / 降敞口**（`cap_slots` 本来允许 0 仓 ⇒ 没改会计口径；`MAX_HOLD=10` 与 `MIN_AVG_NOTIONAL=1.2` 一字未动）；反馈**六数** + `TS_flat_bar`/`TS_flat_frac`（只报不判）。
> 8 轮（`rd-ts-20261208-134416`，24 因子、90.5 min）：**`dd≥1.6` 仍 0/24（中位 0.98、最大 1.372）**；三门 0/24（fee 12 / MAE 12 / dd 0）；净>0 3/24；SOTA 仍未设定；空仓只 3/24 用到 >5%（最激进 48% 空仓 ⇒ dd 1.07、MDD −89%）。
> 🔴 **根因（4 批 93 因子）：`dd↔净年化 +0.876` / `dd↔持有 +0.152`** —— **净>0 的 15 个 dd≥1.6 有 4/15（全是 W24、MDD −21.6%~−54.4%）；净≤0 的 78 个 0/78（max 1.45）** ⇒ **dd 是「有没有 alpha」的投影，不是风控旋钮**：负漂移策略即使敞口 0.27× 权益照样阴跌。
> ⇒ **换方向（判据一字未改，等拍板）**：① 换信号源（订单流）② 换资产/池（A 股：涨跌停+T+1，尾部小一量级）③ 换频率到日线（费用 1/6，但样本少 6 倍）。**别再调目标/阈值**；**别放宽 dd 门**（放进来的 W24 因子 MAE 0.24~0.34 全超）。

>
> ⑳ **面板加新信息列 + 8 轮（2026-12-08 W31）**：`$trades`（4h 笔数）· `$sz`（均笔 USD）· `$mk_prem`（标记价溢价，**滞后 ≤8h、缺口 NaN、不插值**）· `$taker_ls` **改量加权主动买份额 0~1**（唯一被授权的旧列语义变更）⇒ 4h 面板 **43 数据列**。
> 🔴 **`$acct_tot/$acct_chg24` 没做**：`long_short` 池内 4h 桶覆盖**中位 21.9%**、**2025 整年 0 行**（三个 kind 一样差）⇒ 停下条件 2；而 `metrics_5m` 覆盖 99.98% ⇒ 是 `long_short` 表没落全。
> 🔴 **更正 W30**：笔数↔成交量的 0.786 是**币本位**；USD 口径 `$qv` 下 **0.947**（`$sz` 0.799）⇒ 笔数/均笔规模**要对 `$qv` 残差化才有新意**；真独立的只有 `$mk_prem`（−0.184）与量加权 `$taker_ls`（0.440）。
> 8 轮（`rd-ts-20261208-160656`，24 因子、104.8 min）：**新列使用率 15/24（62%）**（`$mk_prem` 10 最多）；**毛腿合计中位 −0.1346 ⇒ 证伪成立（没带来 alpha）**；fee 12 / MAE **17** / dd **1** → **三门同过 1/24（首次）**，但那个 `PremiumFastSlowGate` 是**降险产物**（敞口 0.118×、空仓 55%、净 −0.123、long-beta）；双正/净正 **0/24**。
> 变异 3/3 全红；重建两次逐列一致（42 列 max|Δ|=0，`$funding_sum` 2.7e-20）。
>
> ㉑ **残差化列 + 8 轮（2026-12-08 W32）**：`$trades_resid` / `$sz_resid` = `log1p(笔数)`、`log1p(均笔规模)` 对 `log1p($qv)` 的**逐标的滚动 OLS 残差**的 z（**窗口 360 根 = 60 天**、`min_periods=120`、α/β **`shift(1)`** 只用 ≤t−1、残差除以自身滚动 std）⇒ 4h 面板 **45 数据列**。与 `$qv` 的 within-ρ **±0.034**（门 0.10）。
> 🔴 **三个必须记住的数**：① **两列互为镜像 ρ=−0.999995**（`log(额/笔数)=log(额)−log(笔数)`）⇒ **只 1 维，当一维用**（字段卡/两版模板都写了）；② **R²=0.955**（qv 解释 log 笔数 95.5% 方差）⇒ 残差只 4.5% 方差、与原始 `$trades` 的 ρ 只有 0.208 是**算术必然**（别按「应仍较高」去调）；③ **ρ(残差,`$rv24`)=0.198** ⇒ 残差带波动成分。
> 窗口为什么 360：三条都过 \|ρ\|<0.10，但 720 要付 **dev 覆盖 −6.4pp / 2023H1 砍一半**；180 的 β 两半差更大。探针 → `_w32_probe.csv`。
> ⚠️ **重算边界**：面板从 2023-01-01 起、残差用了 2022-09-01 预热段 ⇒ 只用面板重算时**每只前 760 根**必然对不上（不是 bug），之后 max\|Δ\| 6.9e-07。
> 8 轮（`rd-ts-20261208-203442`，24 因子 ok 23、90.4 min）：**用 resid 列 12/24（50%）、原始 `$trades/$sz` 0/24** ⇒ 提示被照做；**毛腿合计中位 −0.1603 ⇒ 证伪成立**；fee **19** / MAE **8** / dd **4** → **三门同过 4/24**，但**四个全是低敞口（0.14~0.39×）、毛腿 ≤+0.017、净全负** ⇒ **fee+dd 在低敞口下可伪造（第二次复现）**；净>0 1/24（唯一那个是 long-beta：涨段 +3.24/跌段 −1.15、MAE 0.344）。`dev_pass` 0、SOTA 未设。
> 🔴 **诊断（把「信息无用」与「用法不对」分开）**：逐标的时序 IC vs 未来 1/3/6 根 —— `$trades_resid` **+0.020/+0.023/+0.026、81% 标的同号**，原始 `$trades` −0.009/−0.011/−0.020（27% 同号）⇒ **列不是噪声**，8 轮没换来毛腿是**用法/口径**问题（IC 0.026 撑不起 4bp/边 + 2× 敞口 + 四门）。⚠️ 诊断非策略结论。
> 变异 3/3 全红（全样本拟合→5 条红 / 去逐标的→7 / 残差改回原始比值→6）；`_w32_panel_test.py` 28 条；仓库侧 W32 段 14 条；xs 133/11/ALL + ts 四件全 PASS。
> **时序栈口径（2026-12-03 起）**：`TS_ann`/`s*_ann` = **价格口径（不含资金费）**；`TS_net_ann`/`s*_net_ann`/`{seg}_net_ann`
> = **含资金费净年化**（收与支都算）；`TS_fund_ann` = 资金费腿（负=支出）；`TS_fund_note` = 折算口径说明。
> **11-23 及更早的读数按价格口径读**，与解冻后不可直接比。折算规则：`$funding_sum` 原样用、
> `$fund`（ffill 的单次费率）必须 ÷ 逐标的结算周期（实测 4h/8h 两种）。
>
> **模型（2026-12-04 起）**：两个 driver 的 `--model` 留空 = 启动**探活**自动挑免费模型
> （`model_select.py`：hy4 → iceman → beam → hungerg，全不可用 ⇒ fail-closed，**绝不回落付费**）。
> `hy4-flash-free` 已于 2026-12-04 从 OpenCode Go 套餐下线（`opencode models` 仍列它，别信目录）。
>
> **重复检测（2026-12-04 起）**：每轮 `factor_rN.py` 与历史任一轮 sha256 相同 ⇒ 判 `duplicate`
> （不计产出）→ 带「必须换机制」重试一次 → 仍重复则 `duplicate_stop` 并 **rc=3**（后续轮次不跑）。
> 因子文件顶部应写 `MECHANISM = "…"` / `HYPOTHESIS = "…"` 供下一轮去重。

- 🔴 **踩过**：时序任务模板明明要求 `ts_oracle.py`，agent 加载本 skill 后被横截面语境带偏，**跨目录去跑横截面 `_oracle.py`**；而 driver 只查 `METRICS` 能否解析、不校验 key 集，于是跑错还当成功。
- 🔴 **踩过（2026-12-04 W12）**：模型会写**裸列名**（`panel["ret24"]`），而 1h 面板的列**一律带 `$`**（`$ret24`）⇒
  `KeyError: missing columns` → 自愈重试 3 次全废、该因子记 failed（轮次继续）。因子文件里取列一律用 `$` 前缀。
- **铁律**：跑哪个赛道，就用那个赛道**自己目录里的 oracle**（按任务模板给的**绝对路径**），不许跨栈调用。
- **driver 必须校验 METRICS key 集与赛道匹配**：横截面必含 `IC/days`（`native_driver.py::ORACLE_KEYS`），时序必含 `TS_score`（`ts\ts_native_driver.py::TS_ORACLE_KEYS` = `{TS_score,TS_ann,TS_pass_seg}`，两侧均已实现）。缺键 / 跑错 ⇒ 判该轮自验无效。
- 两赛道均只对拍/单元级验证，**真实 OpenCode 多轮未起**（花钱且耗时 >5min，交生产模式错开起轮）。归位自检：`cli.py ts-native-doctor` / `ts-native-selftest`。
