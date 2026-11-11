"""strategy CLI —— 策略层人机双接口（方案 §6.3：终端优先，--json 走 envelope schema=1）。

一期覆盖研发循环（loop）命令组；回测执行由 loop step backtest 自动接通完整管线：
  策略文件 → loader.load → runner.run_to_parquet → strategy.exe backtest（阶段 3 撮合）
结果只摘"窄指标"（perf/stats —— 方案 §6.4：**代码算数，Agent 解读**）。

退出码对齐 sim_train：0 成功 / 1 业务拒绝 / 2 用法错误 / 3 内部错误。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .errors import BadArgs, StrategyError
from .loop import REVIEW_POINTS, STEPS, Loop
from .pipeline import STRATEGY_EXE
from .verdict import DEFAULT_BTC_SYMBOL

# 显示宽度：唯一实现 = `scripts/v2/宽度.py`（DEF-20261110-67）——同 `dblink._lakedb()` 的按需入 path
_SV2 = Path(__file__).resolve().parents[2] / "scripts" / "v2"
if str(_SV2) not in sys.path:
    sys.path.insert(0, str(_SV2))
from 宽度 import disp_width as _disp_width, pad as _pad_by_width  # noqa: E402

SCHEMA = 1
#: `--mode rolling` 的**实现状态**（缺陷单 DEF-20261022-05，2026-10-22 定）。
#:
#: True  = **只是目录标签**：能过值域校验、产物目录按 `_rolling` 命名，但管线里**没有**
#:         滚动/多折逻辑（与 `--mode full` 行为完全一致）。要 IS/OOS 请用 `strategy sweep`。
#: False = pipeline 里真有 walk-forward 分支（`--folds/--oos-days` 产多折 + IS/OOS 汇总）。
#:
#: 🔴 这是**唯一开关**：`tests\test_backtest_cli.py` 的 `[mode]` 段按它校验「文档与实现必须一致」
#: —— 实现了折叠逻辑却没翻这个值、或翻了却没实现，判据都会红。改状态时**三处文档同步**：
#: 本文件 USAGE / `scripts\v2\CLI注册表.py`（= CLI清单.md 的生成源）/ `.agents\docs\回测产物规范.md`。
ROLLING_IS_LABEL_ONLY = True

USAGE = r"""
strategy —— A-data 策略层 CLI（阶段 5：研发循环）

⚠ 运行位置：须在 E:\A-data\apps 目录下执行（或设 PYTHONPATH=E:\A-data\apps），
   否则报 "No module named strategy"（2026-09-30 CLI 审计 P2-4 登记）。

用法：
  模拟盘（★ 第三档：逐日推进 + 账户跨日连续；与回测同一套会计/同一个引擎）
  python -m strategy paper --strategy <策略文件> --start YYYYMMDD --end YYYYMMDD
                             --dir <账户目录> [--capital 100000] [--reset] [--json]
      ⚠️ 仅支持 A股/ETF（加密/期货模拟盘未实现；传 `--crypto-anchor` 会被明确拒跑）。
      账户目录即模拟盘状态：cursor.json / account.json / pending.json / state/ / days/<日期>/
      续跑：不给 --reset 就从上一次 cursor.json 的 last_day 之后接着推进（无新交易日则跳过）

  回测（★ 一条命令跑完整管线：数据源 → 信号 → manage 两遍收敛 → 引擎撮合 → 九件套产物）
  python -m strategy backtest --strategy <策略文件>
                              [--pool pool:<池名>[,<池名2>|ts_code ...]]   # 缺省用策略 CONFIG.universe
                              [--start YYYYMMDD] [--end YYYYMMDD]          # 缺省用 CONFIG.period
                              [--params '<JSON>'] [--params-file F]        # params_override（键须已声明）
                              [--universe-mode union|daily]                # 区间制池逐日成分用 daily
                              [--fill-mode next_open] [--sell-fill close] [--defer-max 3]
                              [--capital 100000] [--converge 4] [--converge-tol 0]
                              [--max-positions N]
                              [--manage-state-mode trial|prev]   # A股/ETF 的 manage 参考态
                              [--manage-once]                    # 单轮 manage（只跑真实本金两遍）
                              [--account-loop [--account-loop-segments 4]]   # P3 段间编排（A股/ETF）
                              [--keep-hold]                      # 两遍产物保留 hold 行（方案A/对拍用；缺省关）
                              [--crypto-anchor trial|prev]      # 加密/期货 的 manage 锚点
                              [--mode full|rolling|signal]      # ⚠ rolling 只是**目录标签**
                              [--bars lake] [--ind F] [--out-dir DIR] [--report-root DIR]
                              [--no-report] [--json] [--json-out FILE]
      🔴 `--strategy` **相对路径也可用**（2026-10-26，DEF-20261025-03）：解析顺序 =
      ① 原样（绝对路径 / cwd 相对）→ ② 仓根 `E:\A-data` → ③ `E:\A-data\apps`
      → ④ `E:\A-data\apps\strategy`（包目录，`examples\…` 就在这一层）。
      都找不到时报错会**点名试过哪些基准**（"路径写错"与"相对路径不被支持"从此可区分）。
      🔴 `--mode rolling` 目前**只是目录标签**：不做滚动/多折回测（管线里**没有** rolling 分支，
      行为与 `--mode full` 完全一致）；要 IS/OOS 请用 `python -m strategy sweep`
      （口径见 .agents\docs\回测产物规范.md「★ 模式 rolling」节）。
      `--crypto-anchor prev` = 用**上一轮真实态**做 manage 参考态（目标权重/缩量原语必须带它，
      否则参考态是 capital=1e9 的幻想试跑 ⇒ 目标差额按假权益算）。缺省 trial。
      `--manage-state-mode` 是 A股/ETF 的同名开关（两域机制不同，别混用：传错域一律 rc=2）。
      `--manage-once`（DEF-20261023-04 ②）：单轮 manage —— 只跑真实本金的两遍、跳过 converge
      迭代（止损/止盈类"纯减仓"manage 用；`target_*/reduce` 这类**状态反馈型原语**在单轮模式下
      会 rc=2 拒跑，因为它们要的参考态只有多轮才收敛得出）。
      🔴 `--account-loop`（DEF-20261111-04，2026-11-11）：**P3 段间编排**的正式入口 ——
      把长区间切成 `--account-loop-segments N`（缺省 4）段，段间用**真实账户快照**
      （`--resume-from` / `--emit-account`）推进，策略每段都看到真账户，而不是
      "幻想试跑态 + 冻结参考态"那套开环近似。只支持 A 股/ETF（加密/期货无账户续跑，
      传了 rc=2 并指名）。修复前这个开关只能靠未文档化的
      `loop step --payload '{"account_loop":true,…}'` 旁路触达 —— "能跑但没人知道怎么跑"。
      ⚠️ 带 `--account-loop` 的 run 与两遍路径的读数**不是同一个口径**，别混比。
      缺省即文档五件套（next_open/close/3/1e5/converge=4）；未显式指定的项在 --json 的
      `cli_defaulted` 里回报。manage 策略要的 ind 快照由管线自建，调用侧无需准备。
      🔴 `--converge-tol T`（DEF-20261022-19，2026-10-27）：**收敛判据的容差**，缺省 0 =
      相邻两轮决策集**逐位相同**（原口径，一个比特都不变）。T>0 时改按「行数 + 键列
      （ts_code/action/note/time）逐位 + 数值列（qty/frac/weight/leverage/close_frac/prio）
      相对差 ≤ T」判稳，并把 T 写进产物 `manage.converge_tol`。给"连续量型 manage"
      （`reduce(1-tgt/cur)` / 目标权重差额）一个显式逃生口 —— 那族策略的不动点条件基本
      不可能成立（实测 btc_ts_momentum2 prev 锚点 4/4 轮不收敛）。⚠️ 带 T 的 run 与历史
      run 的 converged 语义**不严格可比**，换个 T 重跑读数会变。
      产物：报告/回测/<策略名>/<时刻>_<区间>_<模式>/（九件套），可 `runs list` 检索。
      🔴 中间产物（bars/ind/decisions/manage_state）默认落
      `工作区\回测\runs\<策略文件名>_<时刻>\`（**约定的临时目录**，可整体清理；
      DEF-20261022-15 修复前误落成工作区根的 `工作区\回测runs\`，已 1,600+ 目录/76GB）。
      正式交付目录 = `报告\回测\...`，两个不是一回事：metrics.json 的 `artifact_dir` 指**后者**。
      🔴 `--end latest`（2026-10-31）：`--end` 收特殊值 `latest` = **库里最后一根 bar 的日期**
      （加密查 `crypto.kline` / A股查 `biz.day_adj`，实测 0.4s）⇒ 老板说"回测到数据库最新"
      就写 `--end latest`，不必先手动查水位（研发时那次为此多花 5 步/92 秒）。
      🔴 `--json-out FILE`（2026-10-31）：把**纯 JSON 信封**写进文件（`json.load` 直接可读，
      不受进度条/横幅污染）。`--json` 仍照旧往 stdout 打信封；两者可同时给。
      ★ **可调参数全表**（解析器实际接受的全部旗标 —— 2026-10-31 补齐：此前 44 个里
      **20 个没写进帮助**，实测导致 Agent 以为"加密成本开关不存在"而空转 13 步）：
        · 加密成本/撮合：`--taker-rate` `--maker-rate` `--slippage` `--exit-fill`
          （成本敏感性 = 用同一策略换这几个值再跑一次，**不要**用 `strategy stress`：
          它重放走 `bars="lake2"`，**只支持 day 频**，5m 域直接 BadArgs）
        · 杠杆/强平：`--leverage` `--leverage-brackets F` `--symbol-filters F`
          （`--notional-lev` 已于 2026-11-02 **移除**：它不是杠杆，是 weight 的乘数；
           要放大名义写 `weight`，或 `frac`+`leverage`）
          `--liq-fee-rate` `--liq-fee-fallback` `--maint-tiers` `--liq-partial`
          `--liq-partial-buffer` `--liq-trigger` `--liq-order|--liq-vs-fill-order`
          `--violent-bar-threshold`
        · **账户级闸**（2026-11-02 交易口径统一 P3，与实盘 risk 同轴）：
          `--max-gross-ratio R`（总名义 ÷ 净值 ≤ R，超限拒单 R_GROSS）
          `--max-margin-ratio R`（Σ保证金 ÷ 净值 ≤ R，超限拒单 R_MARGIN）
          —— 不传 = 不拦；阈值应与实盘 `risk.max_gross_ratio` 一致（生产档 1.60）
        · 状态与中间件：`--emit-state DIR`（trades/positions/equity 三件套）
          `--sizing-ref-rounds N` `--keep-inputs` `--bars-intraday lake[:5min|:15min|:30min]`

  回测结果归因（只读产物，不重跑；四步：持仓结构 / 逐日残差 / 权益极值 / 权重结构）
  python -m strategy diagnose --run <run目录> [--bars <bars.parquet>] [--top 10]
                              [--zombie-days 40] [--self-test] [--json]

  ★ 回测交付读数（★ 跑完回测就该跑这一条：一次算完 交付五要素 + 老板三条线判定）
  python -m strategy verdict --run <run目录> [--btc-symbol BTCUSDT|--no-btc]
                             [--md <报告.md>] [--json-out <envelope.json>] [--json]
      读 run 产物（metrics/run/equity_curve/benchmark_curve）→ 输出：窗口口径绩效 / 三条基准 /
      **numeric 超额 pp** / beta / **beta 中性化年化 alpha（对同池 与 对 BTC，含 t 值）** /
      分季度与月度 / 成本占比 / 「夏普≥1.00 · MDD≤20.41% · alpha≥12.57%」三判据 ⇒ 合格|不合格 /
      没验证项清单。**只读，不重跑**；rc=0 = 读数算出（合不合格看 data.verdict，不是 rc）。
      `--md` 落一页交付报告；`--json-out` 落**纯 JSON 信封**（可直接 json.load，不受进度条污染）。

  ★ 交易复盘（**逐轮盘内路径**：MFE/MAE · 形态分类 · 兑现率 · 分层统计；与 verdict 正交）
  python -m strategy review --run <run目录> [--out DIR] [--precise off|short|all]
                            [--precise-max-bars N] [--no-write] [--md <报告.md>] [--json]
      把 run 的 trades.json 还原成**回合**（方向感知股数级 FIFO；同一 symbol 可同时持多空腿），
      每回合给 价格/保证金两套 MFE/MAE、极值 bar 序号、兑现率、R-multiple、形态分类、精度档；
      再按 逐腿/多空/标的/时段/持有期/入场强度 分层，出 roundtrips.parquet + review.json + review.md。
      `review.json` 另含**逐类聚合**`classification.<形态>`（每类的 Σ毛利/Σ净额/持有/兑现率/峰值三套分母，
      带合计行）与**执行剖面**`execution`（决策→成交→拒单→截断；拒单按原因归并、每个字段标注读自
      哪个文件的哪个键）—— 这两段以前要消费者自己 groupby / 跨 metrics.json 手拼（REQ-20261103-05）。
      **只读 run 产物**（不重跑、不写 `报告\回测\`、不写 `报告\复盘\`），产物缺省落
      `报告\交易复盘\<策略>\<run_id>\`。`--precise short`（缺省）对 hold_bars ≤ N 的回合用 1m
      精算以拿回"同一根 4h bar 内先涨还是先跌"（4h 的 MFE/MAE **幅度**本来就是精确的）。
      rc=0 成功 / 1 判据红（配对不自洽、pnl 对不上、分类不穷尽、路径缺 bar、腿归属失败、
      分类聚合不自洽、执行剖面恒等式不成立 —— **不落盘**）/ 2 参数错或 run 产物缺件 / 3 内部错误。

  六道闸 checklist 体检（方法论判据可跑：缺闸/空实测/机械判据失败都能红）
  python -m strategy gates --strategy <策略文件> [--report-root 报告/回测] [--self-test] [--json]

  python -m strategy loop init    --work <dir> --name <n> [--baseline-id ID] [--json]
  python -m strategy loop status  --work <dir> [--json]
  python -m strategy loop resume  --work <dir> [--json]
  python -m strategy loop step    --work <dir> <step> [--payload JSON | --payload-file F]
  python -m strategy loop iterate --work <dir>   # 审阅B 回应后开下一轮（round+1）
                                  [--ttl MIN] [--json]
  python -m strategy loop review  --work <dir> --action confirm|rewrite|reject [--note TEXT] [--json]
  python -m strategy loop journal --work <dir> [--since-seq N] [--json]

步序（线性，含审阅门）：
  hypothesis →[审阅A]→ code → backtest → feedback → conclusion →[审阅B]→ done | iterate

审阅点超时默认（非交互可降级）：
  hypothesis=confirm（放行假设）  conclusion=iterate（再迭代）  candidate=reject（上线须人显式确认）

step backtest 自动管线（payload 带 strategy/bars 时）：
  loader → run_to_parquet → strategy.exe backtest（close 模式 + defer0）→ 摘 perf/stats 存快照/台账

回测产物（规范正本 apps/strategy/reports.py；产物区 E:\A-data\报告\回测）：
  python -m strategy runs list [策略名] [--root DIR] [--file 子串] [--json]
                                列出运行记录（名称/模式/区间/收益/回撤/夏普/成交）
                                `--file` = 按**源策略文件**筛（文件名或路径子串）：
                                变体沿用 CONFIG.name 时会与基线共用产物目录，靠它分辨
  python -m strategy runs scan [--root DIR] [--report-root DIR] [--json]
                                盘点**临时** run 目录（`工作区\回测\runs\`）：目录数 / 实占 /
                                每个目录的状态（success / success-no-report / unknown）、
                                正式产物证据（marker 的 artifact_dir 或 `run.json.out_dir`
                                反向索引）、`inputs\` 残留。**只读**。
                                （子命令级 --help 一次只打一块：`runs prune --help` 看回收口）
  临时 run 目录回收（缺省只出计划，一个字节都不动）：
  python -m strategy runs prune [--root DIR] [--report-root DIR] [--keep-last N]
                                [--older-than 天] [--per-strategy] [--protect-hours H]
                                [--evidence|--no-evidence] [--plan|--apply] [--json]
                                **缺省 --plan**（一个字节都不动）；`--apply` 是**先移到归档区
                                再删源**（`G:\A-data_archive\回测runs_gc_<日期>\` + `_台账.jsonl`，
                                可回滚）。🔴 缺省**要证据**（`--evidence`）：正式产物
                                `报告\回测\<策略>\<run>\` 不存在 ⇒ 不是候选 ⇒
                                **失败/跑崩 run 的 `inputs\` 永远保留**（DEF-20261026-15）。

  物化缓存（DEF-20261026-16；口径正本 apps/strategy/matcache.py）：
  python -m strategy mat list [--json]
                                （本命令组另有 `mat prune` / `mat verify` / `mat restore`，
                                各自 `--help` 看参数；`mat prune` 缺省 --plan 不删任何东西）
  python -m strategy mat prune [--max-gb N] [--min-age-days D] [--plan|--apply] [--json]
  python -m strategy mat verify --run <run目录> [--json]
  python -m strategy mat restore --run <run目录> [--json]
      bars/ind/entries 按**内容寻址**只存一份（`_cache/mat/<域>/<key[:2]>/<key>.<role>.parquet`），
      run 目录留 `inputs\<原名>.ref.json` 指针（`spec` **整份存** ⇒ 缓存淘汰后仍可重建）。
      🔴 **缺省 `off`**（不设 `ADATA_MAT_CACHE` ⇒ 旧行为，一个字节都不碰）；启用要显式选档：
      `ADATA_MAT_CACHE=pointer`（实体搬进缓存 + 留指针，省盘最多，用前 `mat restore`）或
      `ADATA_MAT_CACHE=link`（与 run 目录**硬链接同一 inode**：物理 1 份、文件照常可读）。
      为什么缺省关：`pointer` 会把 `inputs/` 从实体变指针，而"拿上一次 run 的 bars 当本轮
      `--bars`/`--ind`"是既有用法 ⇒ 全消费方清单/判据没补齐前，缺省开就是开洞（见 matcache.py）。
      `ADATA_MAT_CACHE_ROOT` 可换缓存根（测试夹具）。`mat verify` 三态：entity / cached /
      broken（**不可复现**，rc=1）。

快照导出【🔴 已退役 2026-09-28 · 替代入口 = 策略 CONFIG.bars="lake"（后复权信号 + 原始价撮合双视图）】：
  python -m strategy snapshot --i-know --pool pool:csi800_mainboard
                              --start 20220101 --end 20260828 --out base.parquet
                              [--ind-out ind.parquet --fin-sql f.sql]
                              [--limit N] [--manifest m.json] [--json]
  🔴 **不带 `--i-know` 一律 rc=2（bad_args）且一个文件都不产**：本命令的基础层是**前复权**，
  与双视图消费侧（后复权信号 + 原始价撮合）口径不一致；只有复现历史快照产物才需要它。
  生产回测替代配方：① 策略写 `CONFIG.bars="lake"`；② 要财务列写 `CONFIG.fin_sql="fin_sql/<名>.sql"`
  （管线按 PIT 现算，不再导出快照）；③ `python -m strategy backtest --strategy <文件> --start … --end latest`
  实现模块已移入 `apps\strategy\_retired\snapshot.py`（DEF-20261110-36；`apps\strategy\snapshot.py` 不再存在）
  fin-sql 占位符：{codes} / {start} / {end} / {bars}（显式 replace，SQL 内 {} 不受影响）；
  运行时挂财务库 AS fin2（ducklake_fin，2026-09-29 迁 lake）；内置配方见 apps\strategy\fin_sql\

研究统计（2026-09-26 固化；代码算数，Agent 解读）：
  python -m strategy study events --bars base.parquet --ind ind.parquet
                                  --start 20240116 --end 20260828
                                  [--windows 21,63] [--yoy-min 0] [--diff-q 0]
                                  [--index 000300.SH] [--out events.csv] [--json]
      事件=衍生层 ttm_yoy 跳变首日且>--yoy-min；T+1开盘买入→T+N收盘；超额=同期指数；
      --diff-q 0.1 = 事件日 diff ≤ 该股近250日 10% 分位才入选（0=关闭）
  python -m strategy study trades --run <run目录> [--bars base.parquet] [--out x.csv] [--json]
      run 产物 trades.json → FIFO 买卖对（持有时间/盈亏清单/胜率）



成本压力测试（2026-10-12；真引擎重放 —— 与 verify 的「只读不重跑」是两条纪律）：
  python -m strategy stress --run <run目录> [--strategy F] [--only base,worst]
                            [--scenarios '{"my":{"commission_rate":0.001}}']
                            [--keep-inputs] [--out-root DIR] [--json]
  python -m strategy stress --self-test
      场景：base / comm_x2 / comm_x3 / stamp_x2 / slip_x2 / slip_x3 / worst（同向叠加）。
      基线费率取 run 的 effective_params.fees（早于 2026-10-12 的 run ⇒ 引擎缺省并在产物标注）。
      产物：报告\回测\<策略>\_stress\<批次>\{stress.json, report.md}。

参数寻优（2026-10-12；移植自 CHESHI optimize/ 并按本仓口径重写）：
  python -m strategy sweep --spec <spec.json> [--limit N] [--dry-run] [--no-oos]
                            [--keep-inputs] [--out-root DIR] [--json]
  python -m strategy sweep --self-test
      spec：{strategy, period:{start,end}, grid:{参数:[候选值…]}, oos?:{start,end},
             metric?（缺省 window_sharpe）, pool?/universe?, bars?, capital?, max_combos?}
      流程：网格扫描 → 逐参数边际效应/平坦区/稳定性 → 推荐「已测值中距平坦区中点最近者」
            → OOS 只验证（同时跑推荐组与 train 峰顶组做对照）→ 落 _sweep/<批次>/ 三件产物。
      ⚠️ 平坦区 = 向零方向放宽 5%（修掉 CHESHI 在负指标上恒为单点的符号 bug）；
         train 调参 / OOS 只验证；单组大中间件跑完即删，decisions 保留可重放。

后处理验证集（2026-10-11；移植自 CHESHI bt/ 工具箱，口径本地化见 verify.py 头部）：
  python -m strategy verify metrics      --run <run目录> [--annual-days N] [--json]
  python -m strategy verify repro        --run-a <A> --run-b <B> [--json]   # 决策等价（不重跑）
  python -m strategy verify significance --run <run目录> [--n-perm N] [--n-boot N] [--seed S] [--json]
  python -m strategy verify regret       --run <run目录> [--min-profit 0.01] [--json]
  python -m strategy verify turnover     --run <run目录> [--json]
  python -m strategy verify all          --run <run目录> [--json]
  python -m strategy verify --self-test
      只读产物 + 只读 lake，不重跑回测：metrics=Sortino/Calmar/Sterling/盈亏比/连胜连亏；
      significance=符号翻转 p 值 + Bootstrap 95%CI + DW 前置门；regret=FIFO 逐笔配对 + 持有期
      MFE/MAE + 后悔交易占比与止盈线指引；turnover=换手/持仓数/集中度/容量占比。
      ⚠️ 年化日数取引擎自报（A股 244 / 加密 365）；全部分量按**窗口口径**（equity_curve.csv）。
      repro = **决策等价**判据（2026-10-22，DEF-20261022-07）：比两份 decisions_final.parquet 的
      **结构多重集 + frac round(12) 多重集**（PASS/FAIL，rc 0/1）。**不要比 sha256** ——
      DuckDB 并行聚合让 frac 末位抖动（实测同代码同输入两跑 1433 行差 7.1e-15 ≈ 1 ULP），
      sha 判据会结构性假红；repro 的输出同时给 `sha_equal` 作对照证据。

验收 oracle（收益率路径；2026-09-30 CLI 审计 P2-7 补 CLI——此前只能 import）：
  python -m strategy returns --bars base.parquet --weights w.parquet
                             [--price-col close] [--initial 1.0] [--annual-days 365]
                             [--out nav.csv] [--json]
      weights parquet 需含 time/ts_code/weight（同日同票一行）；t 日权重赚 t+1 日收益（无前视）。
      无约束场景下净值应与 strategy.exe backtest 一致 —— 这是「两侧互验」的基准。
      ⚠️ **`--annual-days` 必须与市场匹配**：A 股 244（缺省）/ **加密 365**。
         加密不传会让夏普差 √(365/244) ≈ 22%（2026-10-02 审查 SP-05 修）。
"""


def _ok(cmd: str, data: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps({"schema": SCHEMA, "ok": True, "command": cmd, "data": data},
                         ensure_ascii=False))
    else:
        _print_human(cmd, data)


def _err(cmd: str, code: str, msg: str, as_json: bool, exit_code: int) -> int:
    if as_json:
        print(json.dumps({"schema": SCHEMA, "ok": False, "command": cmd,
                          "error": {"code": code, "message": msg}}, ensure_ascii=False))
    else:
        print(f"[{code}] {msg}", file=sys.stderr)
    return exit_code


def _print_human(cmd: str, data: dict[str, Any]) -> None:
    # 这三组的「人读视图」由命令自己打（`_runs_scan` / `_runs_prune` / `_mat` 是表格 + 说明），
    # 别在这里再 dump 一遍原始 JSON（2026-10-27：DEF-15/16 新增命令时踩到，输出双份）。
    if cmd.startswith(("runs scan", "runs prune", "mat ")):
        return
    if cmd == "loop status" or cmd == "loop resume":
        print(f"循环 {data.get('name')}  第 {data.get('round')} 轮  "
              f"最后步={data.get('last_step') or '—'}  下一步={data.get('next_step') or '—'}  "
              f"{'✅ 已完成' if data.get('finished') else '进行中'}")
        b = data.get("baseline") or {}
        print(f"  基线：{b.get('id')}（{b.get('kind', '')}）  台账 seq={data.get('seq')}")
        if data.get("last_snapshot"):
            print(f"  最近快照：{data['last_snapshot']}")
        pr = data.get("pending_review")
        if pr:
            mark = "（已超时，按默认处理）" if pr.get("expired") else ""
            print(f"  ⏳ 待审阅 #{pr['id']} 点={pr['point']} 到期={pr['expires']}{mark}")
            print(f"     回应：python -m strategy loop review --work <dir> --action confirm|rewrite|reject")
    elif cmd == "loop step":
        print(f"步完成：第 {data.get('round')} 轮 {data.get('step')}（seq={data.get('seq')}）")
        rv = data.get("review")
        if rv:
            print(f"  ⏳ 审阅点已提交 #{rv['id']} 点={rv['point']} 到期={rv['expires']}"
                  f"（超时默认 {rv['default_on_timeout']}）")
            print(f"     回应：python -m strategy loop review --work <dir> --action confirm|rewrite|reject")
        if data.get("finished"):
            print("  ✅ 本轮闭环完成")
        bt = data.get("backtest")
        if bt:
            p = bt.get("perf", {})
            s = bt.get("stats", {})
            print(f"  📊 回测（代码算数）：总收益 {p.get('total_return', 0) * 100:+.2f}%"
                  f"  年化 {p.get('annualized', 0) * 100:+.2f}%"
                  f"  回撤 {-(p.get('max_drawdown') or 0) * 100:.2f}%"
                  f"  夏普 {p.get('sharpe')}")
            print(f"     成交 {s.get('trades')} 拒单 {s.get('rejects')}  期末 {s.get('equity_final')}"
                  f"  费用 {s.get('total_fees')}  决策 {s.get('decisions')}")
    elif cmd == "loop init":
        b = data.get("baseline") or {}
        print(f"循环已创建：{data.get('name')} @ {data.get('work')}")
        print(f"  基线：{b.get('id')}（{b.get('kind', '')}）")
    elif cmd == "loop review":
        print(f"审阅已回应：#{data.get('id')} 点={data.get('point')} → {data.get('action')}"
              + (f"  备注：{data.get('note')}" if data.get("note") else ""))
    elif cmd.startswith("study"):
        for key, label in (("abs", "绝对"), ("excess", "超额")):
            for k, v in data.items():
                if k.startswith(f"{key}_") and isinstance(v, dict):
                    w = k.split("_")[1]
                    print(f"  {label} {w}: 均值 {v['mean']:+.2f}%  中位 {v['median']:+.2f}%  "
                          f"胜率 {v['win_rate']*100:.1f}%  25~75分位 "
                          f"[{v['p25']:+.2f}%, {v['p75']:+.2f}%]  n={v['n']}")
        g = data.get("by_yoy_bucket") or {}
        if g:
            print("  按 TTM 同比分组（超额口径）:")
            for name, gv in g.items():
                ex = next(iter(gv.values()))
                print(f"    {name:8s} n={ex['n']:4d}  均值 {ex['mean']:+.2f}%  "
                      f"胜率 {ex['win_rate']*100:.1f}%")
        if data.get("ret_pct"):
            r = data["ret_pct"]
            print(f"  已平仓 {data['closed']} 笔：盈亏 均值 {r['mean']:+.2f}%  "
                  f"中位 {r['median']:+.2f}%  胜率 {r['win_rate']*100:.1f}%")
        if data.get("hold_days"):
            h = data["hold_days"]
            print(f"  持有交易日：均值 {h['mean']}  中位 {h['median']}  "
                  f"最短 {h['min']}  最长 {h['max']}")
        if data.get("out_csv"):
            print(f"  明细 {data['out_csv']}")
    elif cmd == "snapshot":
        b = data.get("base") or {}
        print(f"基础层 {b.get('path')}  {b.get('rows'):,} 行 × {b.get('codes')} 码  "
              f"sha256={str(b.get('sha256'))[:16]}…")
        ind = data.get("ind")
        if ind:
            print(f"衍生层 {ind.get('path')}  {ind.get('rows'):,} 行 × {ind.get('codes')} 码  "
                  f"列 {','.join(ind.get('columns') or [])}")
        print(f"区间 {data.get('period')}  耗时 {data.get('seconds')}s  "
              f"manifest {data.get('manifest')}")
    elif cmd == "backtest":
        p = data.get("perf") or {}
        s = data.get("stats") or {}
        w = data.get("window_perf") or {}
        f = data.get("funnel") or {}
        # DEF-20261023-01：源文件名 ≠ CONFIG.name 时**当场点明**（只记不拦）——
        # 修复前横幅只报文件名，人会以为产物也落在同名目录里（实际落在 CONFIG.name 的目录）。
        _mis = ("  ⚠ CONFIG.name≠文件名（源文件 " + str(data.get("strategy_stem")) + ".py，"
                "产物在 " + str(data.get("strategy_name")) + "/ 目录）"
                if data.get("strategy_name_mismatch") else "")
        print(f"回测完成：{data.get('strategy_name')}{_mis}  {data.get('start') or '?'}~{data.get('end') or '?'}  "
              f"{'池 ' + ','.join(data['universe']) if data.get('universe') else '（策略 CONFIG.universe）'}"
              f"  耗时 {data.get('seconds')}s")
        _ad = int(p.get("annual_days") or 244)
        print(f"  引擎口径：总收益 {(p.get('total_return') or 0) * 100:+.2f}%  "
              f"年化({_ad}日) {(p.get('annualized') or 0) * 100:+.2f}%  "
              f"回撤 {(p.get('max_drawdown') or 0) * 100:.2f}%  夏普 {p.get('sharpe')}")
        _sh = w.get("sharpe")
        # 🔴 `--no-report` 时不落 metrics.json ⇒ 窗口口径（含基准/漏斗）**根本没算**。
        #    原先这里仍打印 `+0.00% / 夏普 — / (None 个交易日)`，看起来像"回测没赚钱"，
        #    而实际是"这项没生成"——2026-10-20 实测被误读成回测异常。
        if not w:
            print("  窗口口径：未生成（--no-report 不落 metrics.json；要看窗口口径请去掉该旗标）")
        else:
            print(f"  窗口口径：总收益 {(w.get('total_return') or 0) * 100:+.2f}%  "
                  f"年化(几何,{_ad}日) {(w.get('annualized_geom') or 0) * 100:+.2f}%  "
                  f"夏普 {'—' if _sh is None else _sh}  "
                  f"回撤 {'—' if w.get('max_drawdown') is None else format(-w['max_drawdown'] * 100, '.2f') + '%'}"
                  f"  （{w.get('days')} 个交易日）")
        if w.get("diluted_by_engine_scope"):
            print(f"    ⚠ 引擎 perf 在整段 bars（{w.get('engine_scope_days')} 个交易日，含区间前空仓平坦段）上算，"
                  f"短窗口请以窗口口径为准")
        print(f"  成交 {s.get('trades')} / 拒单 {s.get('rejects')}  胜率 {format((s.get('win_rate') or 0) * 100, '.2f')}%"
              f"  期末权益 {s.get('equity_final')}  费用 {s.get('total_fees')}")
        for _k, _b in (data.get("benchmarks") or {}).items():
            _lbl = "同池等权" if _k == "pool_equal_weight" else _k.replace("index_", "指数 ")
            print(f"  基准 {_lbl}：{( _b.get('return') or 0) * 100:+.2f}%")
        if f:
            _rex, _rna, _rn = (f.get("rejects_execution"), f.get("rejects_not_applicable"),
                               f.get("rejects"))
            _tot = (_rex or 0) + (_rna or 0) if (_rex is not None or _rna is not None) else None
            # 🔴 2026-10-14 缺陷单 F-6：拒单**分两类** —— 「无反向仓可平」是决策不适用，
            # 不是执行失败；执行拒单率 = 执行失败 /(执行失败 + 不适用)，原始拒单数并列供对照。
            _rate = f"{_rex / _tot * 100:.1f}%" if _tot else "—"
            _cls_txt = (f"（执行失败 {_rex} / 决策不适用 {_rna} = 执行拒单率 {_rate}，不含不适用）"
                        if _tot is not None else "")
            print(f"  漏斗：物化码 {f.get('codes_materialized')} → 信号边沿 "
                  f"{f.get('buy_edges') if f.get('buy_edges') is not None else f.get('entries_rows')} → "
                  f"成交 {f.get('trades')} / 拒单 {f.get('rejects')}{_cls_txt} → "
                  f"期末持仓 {f.get('open_positions_end')} 只")
        if data.get("cli_defaulted"):
            print(f"  ★ 未显式指定的口径项（由 CLI 五件套缺省填入）：{', '.join(data['cli_defaulted'])}")
        if data.get("report_error"):
            print(f"  ⚠ 产物落盘失败：{data['report_error']}")
        print(f"  产物：{data.get('run_dir') or data.get('out_dir')}")
    elif cmd == "returns":
        m = data.get("metrics") or {}
        ann = m.get("annual_return", m.get("annualized"))
        sh = m.get("sharpe")
        print(f"收益率路径 {data.get('start')}~{data.get('end')}  {m.get('days')} 个交易日"
              f"（初始净值 {data.get('initial')}）")
        print(f"  期末净值 {data.get('nav_final')}  总收益 {(m.get('total_return') or 0) * 100:+.2f}%  "
              f"年化 {(ann or 0) * 100:+.2f}%  "
              f"夏普 {'—' if sh is None else f'{sh:.2f}'}  "
              f"回撤 {-(m.get('max_drawdown') or 0) * 100:.2f}%")
        if data.get("out_csv"):
            print(f"  明细 {data['out_csv']}")
    elif cmd == "sweep":
        _print_sweep(data)
    elif cmd == "stress":
        _print_stress(data)
    elif cmd.startswith("verify"):
        _print_verify(data)
    elif cmd == "runs list":
        rows = data.get("runs") or []
        print(f"产物区 {data.get('root')}"
              f"{('（策略 ' + data['strategy'] + '）') if data.get('strategy') else ''}"
              f"{('（源文件含 ' + data['file'] + '）') if data.get('file') else ''}"
              f"：{data.get('count')} 条")
        for r in rows:
            def _p(k, _r=r):
                v = _r.get(k)
                return f"{v * 100:+.2f}%" if isinstance(v, (int, float)) else "—"

            def _dd(_r=r):
                v = _r.get("max_drawdown")
                return f"-{v * 100:.2f}%" if isinstance(v, (int, float)) else "—"

            # DEF-20261022-08：`inputs_dirty=true` 的 run **不能当干净基线**（跑动期间 lake 被写过）
            _dirty = ("  ⚠输入并发写" if r.get("inputs_dirty") else "")
            # DEF-20261023-01：源文件名 ≠ CONFIG.name（= 产物目录名）⇒ 变体与基线共用目录。
            # 只标**不一致**的（一致是常态，逐行刷 stem 会把表挤爆）；`--file` 筛选后可看全。
            _var = ("  ⚠变体:源 " + str(r.get("strategy_stem"))
                    if r.get("strategy_name_mismatch") else "")
            print(f"  {r['strategy']:<16} {r['when']} {r['mode']:<7} "
                  f"{r.get('start') or '?'}-{r.get('end') or '?'} "
                  f"收益 {_p('total_return'):>9} 回撤 {_dd():>9} "
                  f"夏普 {r.get('sharpe') if r.get('sharpe') is not None else '—':>6} "
                  f"成交 {r.get('trades') if r.get('trades') is not None else '—':>5}{_dirty}{_var}")
    elif cmd == "loop journal":
        rows = data.get("entries") or []
        print(f"台账 {len(rows)} 条（自 seq {data.get('since_seq')}，最新 {data.get('seq')}）")
        for r in rows:
            print(f"  #{r['seq']:>4} r{r.get('round')} {r.get('actor')}/{r.get('source'):<6} "
                  f"{r.get('kind'):<20} {_short(r.get('payload'))}")
    else:
        print(json.dumps(data, ensure_ascii=False, indent=1))


def _dw(s: Any) -> int:
    """显示宽度（薄壳 → `宽度.disp_width`）：中文对齐不能用 len()。"""
    return _disp_width(str(s))


def _pad(s: Any, width: int, right: bool = False) -> str:
    """按显示宽度补空格（薄壳 → `宽度.pad`）。"""
    return _pad_by_width(str(s), width, ">" if right else "<")


def _vpct(v: Any, signed: bool = True) -> str:
    if not isinstance(v, (int, float)):
        return "—"
    return f"{v * 100:+.2f}%" if signed else f"{v * 100:.2f}%"


def _vnum(v: Any, digits: int = 3) -> str:
    return "—" if not isinstance(v, (int, float)) else f"{v:.{digits}f}"


def _stress(args: list[str], cmd: str, as_json: bool) -> int:
    r"""A 股成本压力测试（真引擎重放）—— 同一策略/区间/参数只改成本口径重跑 N 次。

    ⚠️ 与 verify 的纪律差异：verify 只读产物不重跑；stress **必然重跑**（成本进撮合，
    会改成交价/可买手数/拒单）。故独立成子命令，命令名就把这件事说出来。
    """
    if args and args[0] == "--self-test":
        from .stress import _self_test
        return _self_test()
    run = ""
    strategy = ""
    out_root = ""
    only: list[str] = []
    customs = None
    keep_inputs = False
    i = 0
    while i < len(args):
        k = args[i]
        if k in ("--run", "--strategy", "--out-root", "--only", "--scenarios"):
            v = _get(args, k, i)
            if k == "--run":
                run = v
            elif k == "--strategy":
                strategy = v
            elif k == "--out-root":
                out_root = v
            elif k == "--only":
                only = [s.strip() for s in v.split(",") if s.strip()]
            else:
                try:
                    customs = json.loads(v)
                except json.JSONDecodeError as e:
                    raise BadArgs(f"--scenarios 不是合法 JSON：{e}") from None
                if not isinstance(customs, dict):
                    raise BadArgs("--scenarios 须为对象：{场景名: {费率键: 值}}")
            i += 2
        elif k == "--keep-inputs":
            keep_inputs = True
            i += 1
        elif k.startswith("-"):
            raise BadArgs(f"未知参数 {k}")
        else:
            raise BadArgs(f"多余的位置参数 {k!r}")
    if not run:
        raise BadArgs("stress 缺少 --run <run目录>（产物区 报告\\回测\\<策略>\\<时刻>_<区间>_<模式>）")
    from . import stress as S
    scenarios = S.default_scenarios(S.DEFAULT_RATES)
    total = len([n for n in only] if only else scenarios)

    def _prog(done: int, tot: int, row: dict) -> None:
        if as_json:
            return
        m = (row.get("metrics") or {})
        print(f"  [{done}/{tot}] " + ("✓ " if row.get("ok") else "✗ ") + str(row.get("name"))
              + ("" if row.get("ok") else "  " + str(row.get("error"))[:70])
              + (f"   总收益 {m.get('total_return'):+.4f}  夏普 {m.get('sharpe'):+.4f}  "
                 f"费用 {m.get('fees_total')}" if row.get("ok") else ""), file=sys.stderr)

    data = S.stress(run, strategy=strategy, only=only or None, customs=customs,
                    keep_inputs=keep_inputs, out_root=out_root or None, progress=_prog)
    _ok(cmd, data, as_json)
    return 0


def _print_stress(data: dict[str, Any]) -> None:
    """stress 人读视图（与 --json 同一份数据；零业务逻辑）。"""
    def _f(v: Any, d: int = 4) -> str:
        if v is None:
            return "—"
        return f"{v:+.{d}f}" if isinstance(v, float) else str(v)

    print(f"stress  {os.path.splitext(os.path.basename(data['strategy']))[0]}   批次 {data['batch']}")
    print(f"  run {data['run']}")
    print(f"  区间 {data['period']['start']}~{data['period']['end']}"
          f"   费率来源 {data['base_fees_source']}")
    bf = data["base_fees"]
    print(f"  基线 佣金 {bf['commission_rate']:g} / 最低 {bf['min_commission']:g} 元 / "
          f"印花 {bf['stamp_tax']:g} / 滑点 {bf['slippage_bp']:g}bp")
    print("  " + _pad("场景", 10) + _pad("佣金率", 9) + _pad("印花税", 9) + _pad("滑点bp", 8)
          + _pad("总收益", 11) + _pad("年化", 10) + _pad("夏普", 9) + _pad("回撤", 8) + "费用")
    for r in data["rows"]:
        f, m = r["fees"], r["metrics"]
        if not r["ok"]:
            print("  " + _pad(r["name"], 10) + "失败：" + str(r["error"])[:70])
            continue
        print("  " + _pad(r["name"], 10) + _pad(f"{f['commission_rate']:g}", 9)
              + _pad(f"{f['stamp_tax']:g}", 9) + _pad(f"{f['slippage_bp']:g}", 8)
              + _pad(_f(m.get("total_return")), 11) + _pad(_f(m.get("annualized")), 10)
              + _pad(_f(m.get("sharpe")), 9) + _pad(f"{m.get('max_drawdown')}", 8)
              + f"{m.get('fees_total')}")
    print(f"  判读：{data['verdict']}")
    art = data.get("artifacts") or {}
    if art.get("report"):
        print(f"  产物 {art['report']}（用时 {data['seconds']}s）")


def _print_sweep(data: dict[str, Any]) -> None:
    """sweep 的人读视图（与 --json 同一份数据；界面层零业务逻辑）。"""
    def _g(v: Any) -> str:
        if v is None:
            return "—"
        if isinstance(v, bool):
            return "True" if v else "False"
        return f"{v:g}" if isinstance(v, (int, float)) else str(v)

    if data.get("dry_run"):
        p = data["plan"]
        print(f"sweep 计划（dry-run）  {p['strategy_name']}")
        print(f"  区间 {p['period']['start']}~{p['period']['end']}"
              + (f"   样本外 {p['oos']['start']}~{p['oos']['end']}" if p.get("oos") else "   样本外 无"))
        print(f"  排序指标 {p['metric']}   池 {p.get('universe') or '（策略 CONFIG）'}")
        # 生效数据源（DEF-20261022-06）：修前 dry-run 只给 universe，不给 bars ⇒
        # "32 组全失败"要等跑完才知道（根因还是它）。
        print(f"  数据源 {p.get('bars')}（来源 {p.get('bars_source')}）"
              f"   建议引用口径 {p.get('primary')}")
        print("  网格 " + "   ".join(f"{k}×{v}" for k, v in p["grid_sizes"].items())
              + f"  ⇒ 组合 {p['combos']}（上限 {p['max_combos']}）")
        if p.get("overflow"):
            print(f"  ⚠ 超上限 {p['overflow']} 组 —— 缩小网格或调大 spec.max_combos，否则拒跑")
        return
    plan, an = data["plan"], data["analysis"]
    print(f"sweep  {plan['strategy_name']}   批次 {data['batch']}")
    print(f"  区间 {plan['period']['start']}~{plan['period']['end']}   指标 {an['metric']}"
          f"   组合 {an['n_total']}（成功 {an['n_ok']} / 可用 {an['n_usable']}）"
          f"   用时 {data.get('seconds')}s"
          + ("   ⚠ limited（只跑了前 N 组）" if data.get("limited") else ""))
    print("  " + _pad("参数", 16) + _pad("最佳值", 10) + _pad("平坦区", 16)
          + _pad("推荐值", 10) + _pad("稳定性", 8) + "边际（值:指标）")
    for p in an["params"]:
        i = an["params"][p]
        marg = "  ".join(f"{_g(v)}:{_g(m)}" for v, m in (i.get("marginal") or []))
        fr = "—" if not i.get("flat_region") else f"{_g(i['flat_region'][0])}~{_g(i['flat_region'][1])}"
        print("  " + _pad(p, 16) + _pad(_g(i.get("best")), 10) + _pad(fr, 16)
              + _pad(_g(i.get("recommended")), 10) + _pad(_g(i.get("stability")), 8) + marg[:60])
    n_fail = an["n_total"] - an["n_ok"]
    if n_fail:
        print(f"  ⚠ 失败 {n_fail} 组（原因见产物 rows[].error）")
    oos = data.get("oos")
    if oos:
        print(f"  样本外 {oos['period']['start']}~{oos['period']['end']}（只验证、不改参）")
        for label, key in (("推荐组", "recommended"), ("峰顶组", "peak")):
            blk = oos.get(key)
            if blk:
                m = blk["metrics"]
                print(f"    {label}   窗口夏普 {_vnum(m.get('window_sharpe'), 4)}   "
                      f"总收益 {_vpct(m.get('window_total_return'))}   "
                      f"回撤 {_vpct(m.get('window_max_drawdown'), False)}   成交 {m.get('trades')}")
        if oos.get("verdict"):
            print(f"    判读：{oos['verdict']}")
    else:
        print("  ⚠ 无样本外证据（未配 spec.oos 或 --no-oos）—— 不得据此宣称稳健")
    # ── E1 判据（2026-10-12）：人读视图与 --json 的 e1 块**同源**（界面层零业务逻辑）
    e1 = data.get("e1") or {}
    if e1:
        print("  E1 判据")
        b = e1.get("baseline") or {}
        if b:
            bm = (b.get("metrics") or {}).get(an["metric"])
            print(f"    基线点（不改参数）{json.dumps(b.get('params') or {}, ensure_ascii=False)}"
                  f" → {_vnum(bm, 4)}" + ("" if b.get("ok") else f"   ⚠ 跑失败：{b.get('error')}"))
        c = e1.get("compare") or {}
        if c.get("verdict"):
            print(f"    相对基线：{c['verdict']}")
        o = e1.get("overfit") or {}
        if o.get("verdict"):
            print(f"    过拟合闸门（E1.9）：{o['verdict']}")
        nb = e1.get("neighborhood") or {}
        if nb.get("verdict"):
            print(f"    邻域稳健性（E1.10）：{nb['verdict']}")
    art = data.get("artifacts") or {}
    if art.get("report"):
        print(f"  产物 {art['report']}")


def _print_verify(data: dict[str, Any]) -> None:
    """verify 的人读视图（三形态之一；与 --json 同一份数据，界面层零业务逻辑）。"""
    kind = data.get("kind")
    if kind == "all":
        first = True
        for sec in ("metrics", "significance", "regret", "turnover"):
            sub = data.get(sec)
            if isinstance(sub, dict):
                if not first:
                    print()
                first = False
                _print_verify({**sub, "kind": sec, "run_dir": data.get("run_dir")})
        return
    run = os.path.basename(str(data.get("run_dir") or "").rstrip("\\/")) or "?"
    if kind == "metrics":
        r = data["return"]
        ra = data["risk_adjusted"]
        t = data["trades"]
        ep = data.get("engine_perf") or {}
        p = data.get("period") or {}
        print(f"verify metrics  {run}")
        print(f"  区间 {p.get('start')}~{p.get('end')}（{data['days']} 天 / {data['obs']} 个收益观测，"
              f"年化 {data['annual_days']:.0f} 日）")
        print(f"  窗口口径  总收益 {_vpct(r['total_return'])}   几何年化 {_vpct(r['annualized_geom'])}   "
              f"算术年化 {_vpct(r['annualized_arith'])}   最大回撤 {_vpct(r['max_drawdown'], False)}   "
              f"平均回撤 {_vpct(r['avg_drawdown_window'], False)}")
        print(f"  引擎口径  总收益 {_vpct(ep.get('total_return'))}   年化 {_vpct(ep.get('annualized'))}   "
              f"回撤 {_vpct(ep.get('max_drawdown'), False)}   夏普 {_vnum(ep.get('sharpe'), 4)}"
              f"（整段 bars，obs={ep.get('obs')}）")
        print(f"  风险调整  Sortino {_vnum(ra['sortino'])}   Calmar {_vnum(ra['calmar'])}   "
              f"Sterling {_vnum(ra['sterling'])}（下行观测 {ra['downside_obs']}）")
        print(f"  逐笔      {t['round_trips']} 回合   胜率 {_vpct(t['win_rate'], False)}   "
              f"盈亏比 {_vnum(t['payoff_ratio'])}   PF {_vnum(t['profit_factor'])}   "
              f"均盈 {t['avg_win']} / 均亏 {t['avg_loss']}")
        print(f"            最大连胜 {t['consecutive_wins']} / 最大连亏 {t['consecutive_losses']}"
              f"   最大单笔盈 {t['max_win']} / 亏 {t['max_loss']}")
    elif kind == "significance":
        ci = data.get("ci95")
        print(f"verify significance  {run}")
        print(f"  窗口夏普 {_vnum(data.get('observed_sharpe'), 4)}"
              f"（{data['obs']} obs，年化 {data['annual_days']:.0f} 日）"
              f"   p = {data.get('p_value')}   "
              f"95%CI [{_vnum(ci[0], 4) if ci else '—'}, {_vnum(ci[1], 4) if ci else '—'}]   "
              f"DW {_vnum(data.get('dw'))}")
        print(f"  判定  {data.get('verdict')}")
        if data.get("autocorr_flag"):
            print(f"  ⚠ {data['autocorr_flag']}")
        if data.get("reason"):
            print(f"  ⚠ {data['reason']}")
    elif kind == "regret":
        reg = data.get("regret") or {}
        np_ = data.get("never_profit_loss") or {}
        h = data.get("holding_return") or {}
        print(f"verify regret  {run}")
        if not data.get("pairs"):
            print(f"  {data.get('verdict')}")
            return
        print(f"  配对 {data['pairs']} 笔（MFE 可算 {data.get('pairs_with_mfe')}）   "
              f"未平仓 {sum((data.get('open_positions') or {}).values())} 股"
              f"{('  ⚠ ' + str(data['warnings'][:2])) if data.get('warnings') else ''}")
        print(f"  后悔交易 {reg.get('count')} 笔（占全部 {_vpct(reg.get('ratio_of_all'), False)}，"
              f"占亏损笔 {_vpct(reg.get('ratio_of_losers'), False)}）"
              f"   平均曾涨 {_vpct(reg.get('mean_mfe'))}   平均最终 {_vpct(reg.get('mean_final_return'))}")
        print(f"  从未浮盈的亏损 {np_.get('count')} 笔（{_vpct(np_.get('ratio_of_all'), False)}）"
              f"   持有期 MFE 均值 {_vpct(h.get('mean_mfe'))} / MAE 均值 {_vpct(h.get('mean_mae'))}")
        att = data.get("attribution") or {}
        hb = att.get("holding_days_buckets") or {}
        rb = att.get("return_buckets") or {}
        print("  持有期分档  " + "   ".join(f"{k} {v}" for k, v in hb.items()))
        print("  收益分档    " + "   ".join(f"{k} {v}" for k, v in rb.items()))
        tp = data.get("take_profit_table") or []
        if tp:
            print("  " + _pad("止盈线", 8) + _pad("触发后悔交易", 14) + _pad("占后悔笔", 10)
                  + _pad("平均较实际增益", 16) + "组合均摊")
            for row in tp:
                print("  " + _pad(_vpct(row["line"], False), 8)
                      + _pad(f"{row['hit_pairs']} 笔", 14)
                      + _pad(_vpct(row["hit_ratio_of_regret"], False), 10)
                      + _pad(_vpct(row["avg_gain_vs_actual"]), 16)
                      + _vpct(row["portfolio_avg_delta"]))
            print("  ⚠ 反事实估计：假设止盈线精确成交、不计滑点与跳空（偏乐观上界）")
    elif kind == "turnover":
        tv = data["turnover"]
        po = data["positions"]
        print(f"verify turnover  {run}")
        print(f"  换手  日均单边 {_vpct(tv['daily_one_way_mean'], False)}   "
              f"年化单边 {_vpct(tv['annualized_one_way'], False)}   "
              f"有成交 {tv['days_with_trades']}/{data['days']} 天   最大单日 {_vpct(tv['max_daily_one_way'], False)}")
        print(f"  持仓  均值 {_vnum(po['mean_count'], 2)} 只（活跃日均 {_vnum(po['mean_count_when_active'], 2)}）"
              f"   最多 {po['max_count']}   P95 {po['p95_count']}   空仓 {po['zero_position_days']} 天")
        c = data.get("concentration")
        if c:
            print(f"  集中度  top1 {_vpct(c['top1_mean'], False)}   top3 {_vpct(c['top3_mean'], False)}   "
                  f"HHI {_vnum(c['hhi_mean'], 4)}（{c['days_measured']} 天）")
        cap = data.get("capacity")
        if cap:
            print(f"  容量  占当日成交额 P50 {cap['share_of_daily_amount_p50'] * 100:.4f}%   "
                  f"P95 {cap['share_of_daily_amount_p95'] * 100:.4f}%   最大 {cap['share_of_daily_amount_max'] * 100:.4f}%"
                  f"   超 10% 的观测 {cap['days_over_10pct']} 个")
        if data.get("lake_error"):
            print(f"  ⚠ lake 取数失败，集中度/容量缺省：{data['lake_error']}")
    else:
        print(json.dumps(data, ensure_ascii=False, indent=1))


def _short(v: Any) -> str:
    s = json.dumps(v, ensure_ascii=False) if not isinstance(v, str) else v
    return s if len(s) <= 90 else s[:87] + "..."


def _get(data: list[str], key: str, i: int) -> str:
    if i + 1 >= len(data):
        raise BadArgs(f"{key} 缺少值")
    return data[i + 1]


def _resolve_strategy_path(raw: str) -> str:
    """`--strategy` 路径解析 —— 绝对路径与**相对路径都收**（DEF-20261025-03，2026-10-26）。

    修前：只 `os.path.exists(strategy)` —— 相对路径按 **cwd** 判，而本 CLI 的**标准工作目录是
    `E:\\A-data\\apps`**（`python -m strategy` 必须在那儿跑），策略文件却在 `apps\\strategy\\examples\\…`
    ⇒ 用户写 `examples\\crypto\\x.py`（cwd 相对）**必报「策略文件不存在」**，即使文件就在那里。
    本轮实测：同一文件改绝对路径即 ok=true ⇒ 是**解析基准**问题，不是文件问题。

    解析顺序（写进 `--help` 那种"文档即行为"的清单；**顺序固定**，别按心情改）：
      ① 原样（绝对路径或 cwd 相对 —— **向后兼容**，历史上按 cwd 解析过的不受影响）
      ② 仓根 `E:\\A-data\\`
      ③ `E:\\A-data\\apps\\`
      ④ `E:\\A-data\\apps\\strategy\\`（包目录 —— `examples\\…` 就在这一层，最常用的那个）
    都找不到 ⇒ `BadArgs` 点名**试过哪些基准**（"路径写错"与"相对路径不被支持"从此可区分）。
    """
    p = Path(raw)
    here = Path(__file__).resolve()                       # …/apps/strategy/cli.py
    pkg = here.parent                                     # …/apps/strategy
    cands = [p] if p.is_absolute() else [Path.cwd() / p, p]
    cands += [pkg.parents[1] / p,                            # 仓根
              pkg.parent / p,                                # apps
              pkg / p]                                       # apps/strategy（包目录）
    seen: list[str] = []
    for c in cands:
        s = str(c)
        if s in seen:
            continue
        seen.append(s)
        try:
            if c.is_file():
                return s
        except OSError:
            continue
    raise BadArgs(f"策略文件不存在：{raw}（已尝试：{'; '.join(seen[:5])}）")


# ── 子命令级 `--help`（DEF-20261023-05 C'，2026-10-26）────────────────────────────# 修前：`python -m strategy backtest --help` ⇒ **rc=2「未知参数 --help」**
#   —— 用户/Agent 用最常规的动作问帮助，拿到的是"你参数敲错了"，且**没有任何出路提示**。
# 修法：`--help` 在**任何位置**都 rc=0，并把作用域收窄到该子命令。
# 🔴 为什么不硬编码一份子命令帮助：那会与 `USAGE` 变成**两份真相**（本仓最贵的病）。
#   这里从 `USAGE` **机械抽取**该子命令的用法块（含紧随的缩进说明行）+
#   该块上方的中文标签行 ⇒ 改 USAGE 即改子命令帮助，**物理上不可能漂移**。
KNOWN_SUBCOMMANDS = ("paper", "backtest", "verdict", "review", "diagnose", "gates", "sweep", "stress",
                     "snapshot", "returns", "runs", "study", "verify", "loop", "mat")
_TWO_WORD = ("loop", "runs", "study", "verify", "mat")


def _resolve_sub(argv: list[str]) -> str:
    """argv → 子命令名（`loop step` 这类两词命令按两词取；首个非旗标词即命令）。"""
    words = [a for a in argv if not a.startswith("-")]
    if not words:
        return ""
    if words[0] in _TWO_WORD and len(words) >= 2:
        return words[0] + " " + words[1]
    return words[0]


def _sub_usage(cmd: str) -> tuple[str, str]:
    """从 `USAGE` 抽取 `cmd` 的用法块 → `(标签行, 用法块)`；抽不到返回空（上层降级）。"""
    lines = USAGE.splitlines()
    head = f"python -m strategy {cmd}"
    start = -1
    for i, ln in enumerate(lines):
        if ln.strip().startswith(head):
            start = i
            break
    if start < 0:
        return "", ""
    block: list[str] = []
    for ln in lines[start:]:
        s = ln.strip()
        if not s:                                        # 空行 = 本块结束
            break
        if block and s.startswith("python -m strategy"):
            break
        block.append(ln.rstrip())
    label = ""
    for ln in reversed(lines[:start]):
        if ln.strip():
            if not ln.strip().startswith("python -m strategy"):
                label = ln.strip()
            break
    return label, "\n".join(block)


def _print_sub_help(argv: list[str]) -> int:
    """子命令级帮助。⚠️ **一律 rc=0**：`--help` 是请求，不是用法错误。"""
    cmd = _resolve_sub(argv)
    label, block = _sub_usage(cmd)
    if cmd and block:
        print(f"strategy {cmd}" + (f" —— {label}" if label else ""))
        print("\n用法：")
        print(block)
        print("\n退出码：0 成功 / 1 业务拒绝 / 2 用法错误 / 3 内部错误"
              "    （--json 时错误信封走 stdout）")
        print("全局用法（各子命令一览）：python -m strategy --help")
        return 0
    if cmd:
        print(f"未知子命令 {cmd} —— 没有它的帮助。已知：{', '.join(KNOWN_SUBCOMMANDS)}")
        print("全局用法：python -m strategy --help")
        return 0
    print(USAGE)
    return 0


def _setup_stdio() -> None:
    """人机双接口的编码兜底（2026-10-01，全项目 review 发现）。

    本机 `chcp=936`（GBK）时，打印 ⚠/⏳/✅ 等符号会 `UnicodeEncodeError` ——
    实测 `python -m strategy --help` rc=1（traceback 直接冒到用户面前）、
    `loop status`/`loop step` 在状态已落盘后 rc=3，调用方会误判步骤失败并可能重跑。
    处置按"非交互可降级"（AGENTS.md 硬性约定 2）分场景：
      · **管道/文件**（Agent 调用为主）→ UTF-8：调用方按 UTF-8 读，符号与中文都正确；
      · **交互终端**（本机 GBK）→ 保持 locale 编码、只把不可编码字符降级为 `?`：
        中文正常显示，不会因一个符号整条输出崩掉。
    """
    for s in (sys.stdout, sys.stderr):
        try:
            if getattr(s, "isatty", lambda: False)():
                s.reconfigure(errors="replace")
            else:
                s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:                       # noqa: BLE001 —— 环境不支持 reconfigure 时静默跳过
            pass


def main(argv: list[str] | None = None) -> int:
    _setup_stdio()
    argv = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in argv
    argv = [a for a in argv if a != "--json"]

    if not argv or argv[0] in {"-h", "--help", "help"}:
        print(USAGE)
        return 0 if argv else 2

    # 子命令级 `--help`（DEF-20261023-05 C'）：**任何位置**都 rc=0、作用域收窄
    if "--help" in argv or "-h" in argv:
        return _print_sub_help(argv)

    cmd = (" ".join(argv[:2]) if len(argv) >= 2 and argv[0] in ("loop", "runs", "study", "verify", "mat")
           else (argv[0] if argv else ""))
    try:
        if len(argv) >= 2 and argv[0] == "loop":
            return _loop(argv[1:], cmd, as_json)
        if len(argv) >= 2 and argv[0] == "runs":
            return _runs(argv[1:], cmd, as_json)
        if len(argv) >= 2 and argv[0] == "mat":
            return _mat(argv[1:], cmd, as_json)
        if len(argv) >= 2 and argv[0] == "study":
            return _study(argv[1:], cmd, as_json)
        if len(argv) >= 2 and argv[0] == "verify":
            return _verify(argv[1:], cmd, as_json)
        if argv and argv[0] == "sweep":
            return _sweep(argv[1:], cmd, as_json)
        if argv and argv[0] == "stress":
            return _stress(argv[1:], cmd, as_json)
        if argv and argv[0] == "snapshot":
            return _snapshot(argv[1:], cmd, as_json)
        if argv and argv[0] == "paper":
            return _paper(argv[1:], cmd, as_json)
        if argv and argv[0] == "backtest":
            return _backtest(argv[1:], cmd, as_json)
        if argv and argv[0] == "returns":
            return _returns(argv[1:], cmd, as_json)
        if argv and argv[0] == "diagnose":
            return _diagnose(argv[1:], cmd, as_json)
        if argv and argv[0] == "gates":
            return _gates(argv[1:], cmd, as_json)
        if argv and argv[0] == "verdict":
            return _verdict(argv[1:], cmd, as_json)
        if argv and argv[0] == "review":
            return _review(argv[1:], cmd, as_json)
        raise BadArgs(f"未知命令 {argv[0]}（python -m strategy --help）")
    except BadArgs as e:
        return _err(cmd or "strategy", e.code, e.message, as_json, 2)
    except StrategyError as e:
        return _err(cmd or "strategy", e.code, e.message, as_json, 1)
    except Exception as e:  # noqa: BLE001 —— 兜底对齐退出码 3
        return _err(cmd or "strategy", "error", f"{type(e).__name__}: {e}", as_json, 3)


_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _paper(args: list[str], cmd: str, as_json: bool) -> int:
    r"""`paper` 子命令：**模拟盘（第三档）** —— 逐日推进 + 账户跨日连续。

    与 `backtest` 的区别只有一处：**每天只跑一次、账户从磁盘续跑**（同一套会计、同一个引擎）。
    所以它的终态应当与「同样决策集的一次跑」等价（判据见
    `工作区\策略层架构调整_20261019\_P6_执行层对拍.py`：实测 ≤0.2% 初始资金）。

    用法：
        python -m strategy paper --strategy <文件> --start 20260901 --end 20260930 \
            --capital 100000 --dir <账户目录> [--reset] [--json]

    账户目录（**这就是模拟盘状态**，可备份/续跑）：
        cursor.json / account.json / pending.json / state/ / days/<date>/

    ⚠️ 准备阶段会先跑一次基准回测（落 `<dir>/_prep`）拿 bars 快照 + entries + ind ——
       自己重造这三样必然与管线分叉，多花 ~30s 换"同源"是值得的。
    """
    from pathlib import Path

    from .pipeline import run_backtest_pipeline
    from .paper import run_paper
    from .sources import DEFAULT_DOMAIN, resolve_domain, domain_manage
    from .loader import load as load_strategy

    strs = {"--strategy": "", "--start": "", "--end": "", "--dir": "", "--exe": "",
            # DEF-20261022-13 的 paper 侧：**接受参数但 fail-closed 说明它在这条路上无效**
            # —— `run_paper` 走的是 A股/ETF 的直连式 `run_manage(anchors_dir=…)`，
            # 加密/期货的模拟盘尚未实现 ⇒ 静默收下这个旗标才是真缺陷。
            "--crypto-anchor": ""}
    nums: dict[str, float] = {}
    reset = False
    i = 0
    while i < len(args):
        k = args[i]
        if k in strs:
            strs[k] = _get(args, k, i)
            i += 2
        elif k == "--capital":
            try:
                nums[k] = float(_get(args, k, i))
            except ValueError:
                raise BadArgs("--capital 须为数字") from None
            i += 2
        elif k == "--reset":
            reset = True
            i += 1
        elif k.startswith("-"):
            raise BadArgs(f"未知参数 {k}")
        else:
            raise BadArgs(f"多余的位置参数 {k!r}")

    strategy = strs["--strategy"]
    if not strategy:
        raise BadArgs("paper 缺少 --strategy <策略文件路径>")
    strategy = _resolve_strategy_path(strategy)
    if strs["--crypto-anchor"]:
        _v = strs["--crypto-anchor"]
        if _v not in ("trial", "prev"):
            raise BadArgs(f"--crypto-anchor 须为 trial|prev，得到 {_v!r}")
        raise BadArgs(
            "paper 目前只支持 A股/ETF（直连式 `run_manage`：真实账户逐日推进），"
            f"加密/期货的模拟盘尚未实现 ⇒ `--crypto-anchor {_v}` 在这条路上**没有落点**"
            "（收下不改行为 = 静默降级，故直接拒跑）。要跑加密锚点回测请用："
            "`python -m strategy backtest --crypto-anchor prev ...`")
    adir = strs["--dir"]
    if not adir:
        raise BadArgs("paper 缺少 --dir <账户目录>（模拟盘状态就存在这里）")
    start = strs["--start"].replace("-", "")
    end = strs["--end"].replace("-", "")
    for _v, _n in ((start, "--start"), (end, "--end")):
        if not (_v and len(_v) == 8 and _v.isdigit()):
            raise BadArgs(f"{_n} 须为 8 位日期（YYYYMMDD）")
        try:
            datetime.strptime(_v, "%Y%m%d")
        except ValueError:
            raise BadArgs(f"{_n} 不是合法日历日：{_v!r}") from None
    capital = float(nums.get("--capital") or 1e5)
    exe = strs["--exe"] or STRATEGY_EXE

    adir_p = Path(adir)
    prep = adir_p / "_prep"
    if reset:
        import shutil
        for _p in (adir_p / "cursor.json", adir_p / "account.json", adir_p / "pending.json"):
            if _p.exists():
                _p.unlink()
        shutil.rmtree(adir_p / "state", ignore_errors=True)

    # ① 准备：一次基准回测（拿 bars / entries / ind，且顺带给出同源对照读数）
    base = run_backtest_pipeline({
        "strategy": strategy, "start": start, "end": end,
        "out_dir": str(prep), "report_root": None, "exe": exe, "capital": capital,
    })
    bars = str(prep / "inputs" / "bars.day.parquet")
    entries = str(prep / "entries.parquet")
    if not (os.path.exists(bars) and os.path.exists(entries)):
        raise BadArgs(f"准备阶段没产出 bars/entries（{prep}）—— 该域可能不支持模拟盘")
    ind_p = prep / "inputs" / "ind.day.parquet"
    rd = resolve_domain(strategy) or DEFAULT_DOMAIN
    st = load_strategy(strategy)

    # ② 逐日推进
    res = run_paper(
        strategy=strategy, bars=bars, entries_parquet=entries,
        start=start, end=end, capital=capital, account_dir=str(adir_p), exe=exe,
        manage_fn=domain_manage(rd) if st.manage is not None else None,
        strategy_obj=st,
        ind_path=str(ind_p) if ind_p.exists() else None,
        resume=not reset,
    )
    bs = (base.get("stats") or {})
    data = {
        "account_dir": str(adir_p), "days": res.get("days"),
        "first": res.get("first"), "last": res.get("last"),
        "trades": res.get("trades"), "cash_final": res.get("cash_final"),
        "baseline": {"trades": bs.get("trades"), "cash_final": bs.get("cash_final")},
        "note": ("模拟盘用**真实账户**逐日推进；基准的 manage 在幻想态下调参 ⇒ 两者交易数不同，"
                 "那个对比不作判据。执行层等价性用 `_P6_执行层对拍.py` 判（≤0.2% 初始资金）。"),
        "skipped": res.get("skipped", False),
    }
    if as_json:
        print(json.dumps({"schema": 1, "ok": True, "command": "paper", "data": data},
                         ensure_ascii=False))
        return 0
    if data["skipped"]:
        print(f"无新交易日可推进（{res.get('reason')}）")
        print(f"账户目录：{adir_p}")
        return 0
    print(f"模拟盘推进 {data['days']} 天（{data['first']} ~ {data['last']}）"
          f"  成交 {data['trades']} 笔  期末现金 {data['cash_final']}")
    print(f"  同源基准：成交 {data['baseline']['trades']} 笔  "
          f"期末现金 {data['baseline']['cash_final']}（对比不作判据，理由见 --help）")
    print(f"  账户目录：{adir_p}（cursor.json / account.json / pending.json / days/）")
    return 0


def _unique_run_dir(root: str, name: str, stamp: str) -> str:
    """中间件 run 目录路径：`<root>/<策略名>_<时刻>`，**同名已存在时自动加 `_2/_3…`**。

    为什么必须有（2026-11-01 实测，老板问"三种组合"时踩到）：
        两个回测在**同一秒**启动 ⇒ 目录名完全相同 ⇒ 两个进程写**同一个目录**：
        后到的那个在信号阶段炸 `IO Error: Could not move file: 拒绝访问`（因为另一个
        进程正持有 `tmp_decisions.parquet`），而目录里**留下两份产物**
        （`decisions.parquet` + `tmp_decisions.parquet`）——**真跑完会互相污染**，
        是数据完整性隐患，不只是"跑失败"。

    判据：`tests/test_backtest_cli.py` 的 `[0]` 组（同一 stamp 连调三次必须得到
    `_…`/`_…_2`/`_…_3` 三个不同路径）。
    """
    base = os.path.join(root, f"{name}_{stamp}")
    if not os.path.exists(base):
        return base
    n = 2
    while True:
        cand = os.path.join(root, f"{name}_{stamp}_{n}")
        if not os.path.exists(cand):
            return cand
        n += 1


def _run_meta_for_governance(artifact_dir: str | None, res: dict, pl: dict) -> dict:
    """取本 run 的元数据（物化缓存 spec 与 marker 的证据源）。

    **优先读产物区那份 `run.json`** —— 它是产物层写的权威记录（含 `pool` 的成员指纹、
    `start`/`end`、`bars` 基名），比在 CLI 侧重新拼一遍可靠。`--no-report` 时退回最小集
    （只剩 start/end/bars：spec 会弱一些，但 `sha256` 内容比对仍然拦得住误复用）。
    """
    if artifact_dir:
        p = os.path.join(str(artifact_dir), "run.json")
        if os.path.isfile(p):
            try:
                with open(p, encoding="utf-8") as f:
                    d = json.load(f)
                if isinstance(d, dict) and d:
                    return d
            except Exception:                        # noqa: BLE001 —— 读不到就退回最小集
                pass
    bars = res.get("bars_source") or {}
    return {"start": res.get("start"), "end": res.get("end"),
            "bars": f"bars.{bars.get('freq') or 'day'}.parquet",
            "pool": res.get("pool") or {}}


def _post_run_governance(*, res: dict, pl: dict, out_dir: str, strategy: str,
                         mode: str) -> dict:
    r"""回测**成功**之后的三件治理活：物化缓存 → run 标记 → run 目录回收计划。

    | 步骤 | 缺陷单 | 干了什么 | 失败时 |
    |:--|:--|:--|:--|
    | ① 物化缓存 | DEF-20261026-16 | `inputs/` 里的 bars/ind/funding 收进 `_cache/mat`，原地留指针 | 告警（原地保留实体） |
    | ② run 标记 | DEF-20261026-15 / -22-15 | `run.marker.json`：status + `run_id` + `artifact_dir` | 告警 |
    | ③ 回收计划 | DEF-20261026-15 / -22-15 | `auto_gc()`：**缺省只出计划**（`ADATA_RUNS_GC=plan`） | 告警 |

    三条纪律：
    1. **绝不阻断回测**：每步独立 `try/except`，异常只进 stderr + 返回值（产物已经落盘了）；
    2. **只碰中间件**：`inputs/` 下可缓存前缀的 parquet + run 目录的 marker；
       `decisions*` / `manage_state*` / `metrics.json` / `run.json` 一件不动；
    3. **缺省不删任何东西**：③ 的 `apply` 要显式 `ADATA_RUNS_GC=apply`（删数据 = 老板拍板项）。
    """
    gov: dict[str, Any] = {}
    artifact = res.get("artifact_dir") or res.get("run_dir")
    artifact = os.path.abspath(str(artifact)) if artifact else None
    run_id = os.path.basename(artifact) if artifact else None
    stem = res.get("strategy_stem") or os.path.splitext(os.path.basename(strategy))[0]
    # ① 物化缓存
    try:
        from . import matcache as _mc

        gov["mat_cache"] = _mc.pack_run(
            out_dir, run_meta=_run_meta_for_governance(artifact, res, pl),
            bars_source=res.get("bars_source"), inputs_block=res.get("inputs"),
            strategy_path=strategy)
    except Exception as e:                           # noqa: BLE001 —— 治理失败不阻断回测
        gov["mat_cache"] = {"mode": "error", "reason": f"{type(e).__name__}: {e}"}
        print(f"[warn] 物化缓存入账失败（不阻断回测）：{type(e).__name__}: {e}", file=sys.stderr)
    # ② run 标记（成功才有；失败的 run 由调用方在异常路径处理 —— 缺 marker = 不是回收候选）
    try:
        from . import runs_lifecycle as _rl

        status = "success" if (artifact and os.path.isdir(artifact)) else "success-no-report"
        gov["marker"] = _rl.write_marker(
            out_dir, status=status, artifact_dir=artifact, run_id=run_id,
            strategy_stem=stem,
            extra={"mode": mode, "inputs_pruned": res.get("inputs_pruned"),
                   "mat_cache": {k: gov["mat_cache"].get(k)
                                 for k in ("mode", "stored", "reused", "freed_mb", "reason")
                                 if k in gov["mat_cache"]}})
    except Exception as e:                           # noqa: BLE001
        gov["marker"] = {"error": f"{type(e).__name__}: {e}"}
        print(f"[warn] run.marker.json 写入失败（不阻断回测）：{type(e).__name__}: {e}",
              file=sys.stderr)
    # ③ 回收计划（缺省 plan：只出数字不删）
    try:
        from . import runs_lifecycle as _rl

        g = _rl.auto_gc()
        gov["runs_gc"] = g
        if g.get("candidates_n"):
            print(f"[gc] 临时 run 目录：{g['candidates_n']} 个候选 / {g['reclaim_mb']} MB"
                  f"（模式 {g['mode']}；真回收 `strategy runs prune --apply`）", file=sys.stderr)
    except Exception as e:                           # noqa: BLE001
        gov["runs_gc"] = {"mode": "error", "reason": f"{type(e).__name__}: {e}"}
    return gov


def _backtest(args: list[str], cmd: str, as_json: bool) -> int:
    r"""backtest 子命令：**一条命令跑完整回测管线**（2026-10-07 新增）。

    为什么要有：`run_backtest_pipeline(pl)` 一直是**纯 Python API** —— 技能里的模板也是
    一段 Python 代码，于是「跑一次回测」的自然产物就是「写一个脚本」：脚本不可检索、
    口径靠人抄（2026-10-07 B2 两月窗口实测：为一次回测写了 6 个脚本，其中 5 个是在
    补框架该给的东西）。本子命令把同一条管线接到 CLI 上：参数进、九件套产物出，
    agent 不必再写 runner。

    铁律（与 backtest-cli 技能一致）：
      · **缺省 = 文档五件套**（next_open / close / 3 / 1e5 / converge=4）；
        未显式指定的项记进返回值的 `cli_defaulted`（可审计，不冒充显式传参）；
      · manage 策略要的 ind 快照由**管线自己物化**（`sources.materialize_ind_lake`，
        2026-10-07），调用侧不必再准备 `pl[`ind`]`；
      · 产物照旧落九件套 + 注册进 `runs list`；`--no-report` 才跳过产物区；
      · `--json` 走 envelope schema=1，退出码 0/1/2/3 与其它子命令同契约。
    """
    strs = {
        "--strategy": "", "--pool": "", "--start": "", "--end": "",
        "--params": "", "--params-file": "", "--bars": "", "--bars-intraday": "", "--ind": "",
        "--out-dir": "", "--report-root": "", "--universe-mode": "", "--manage-state-mode": "",
        # 2026-10-31：纯 JSON 信封落文件（stdout 里信封与进度条混在一起，Agent 只能"抓
        # `{"schema"` 偏移再切" —— 实测为此多花 4 步；写文件 = 直接 json.load）。
        "--json-out": "",
        # 加密/期货的**锚点模式**（DEF-20261022-13）：此前只能走库内
        # `run_backtest_pipeline(pl["crypto_anchor"]="prev")` —— CLI 用户根本够不到，
        # 于是「目标权重/缩量型 manage 需要真实参考态」这条在本仓等于没有实现。
        "--crypto-anchor": "",
        "--fill-mode": "", "--sell-fill": "", "--mode": "",
        # 状态三件套输出目录（manage 契约）。**三域共用**：引擎 `--emit-state` 落
        # trades/positions/equity 三张表；此前只有 Python 侧直接调 exe 的 manage 路径能用，
        # CLI 用户拿不到（2026-10-13 接续轮补齐，期货域同时打通 `--market fut` 的落盘）。
        "--emit-state": "",
        # 加密：杠杆/强平口径（2026-10-23，杠杆体系 P0/P1）—— 此前这些引擎旗标
        # 在 CLI 上**没有入口**（只能靠脚本直调 exe 或写死进策略），扫描脚本够不到。
        "--leverage": "", "--liq-fee-rate": "", "--maint-tiers": "", "--exit-fill": "",
        "--taker-rate": "", "--maker-rate": "", "--slippage": "",
        "--notional-lev": "", "--leverage-brackets": "", "--symbol-filters": "",  # 前者已移除（只报错）
        "--liq-fee-fallback": "", "--liq-partial-buffer": "", "--liq-trigger": "",
        # 账户级闸（2026-11-02 交易口径统一 P3）：总名义÷净值 / Σ保证金÷净值。
        # 不传 = 不拦（存量 run 行为不变）；与实盘 risk.max_gross_ratio 同轴。
        "--max-gross-ratio": "", "--max-margin-ratio": "",
        # DEF-20261024-02（2026-10-24）：bar 内「强平 vs 开盘撮合」次序
        # （**缺省 fill_first = 正确语义**；`legacy_liq_first` 仅复现 2026-10-24 之前的 run）。
        # 别名 `--liq-vs-fill-order`。`--violent-bar-threshold` 只影响观测项
        # `crypto.fill_slippage_exposure`，**不影响成交**。
        "--liq-order": "", "--liq-vs-fill-order": "", "--violent-bar-threshold": "",
    }
    nums: dict[str, float] = {}          # 只在显式给出时进 pl（缺省由本函数补五件套）
    given: set[str] = set()
    i = 0
    while i < len(args):
        k = args[i]
        if k in strs:
            strs[k] = _get(args, k, i)
            given.add(k)
            i += 2
        elif k in ("--defer-max", "--capital", "--converge", "--max-positions",
                   "--sizing-ref-rounds", "--converge-tol", "--account-loop-segments"):
            try:
                nums[k] = float(_get(args, k, i))
            except ValueError:
                raise BadArgs(f"{k} 须为数字") from None
            given.add(k)
            i += 2
        elif k == "--no-report":
            given.add(k)
            i += 1
        elif k == "--keep-inputs":
            # DEF-20261026-17：缺省**不保留** run 目录里可重建的大中间件（bars/ind/entries）；
            # 该旗标显式保留（研究/归档/要拿原始 bars 复现时用）。
            given.add(k)
            i += 1
        elif k == "--liq-partial":
            given.add(k)
            i += 1
        elif k == "--manage-once":
            # DEF-20261023-04 ②：单轮 manage 模式（只跑真实本金的两遍、跳过收敛迭代）
            given.add(k)
            i += 1
        elif k == "--account-loop":
            # DEF-20261111-04：P3 段间编排的**正式开关**（此前只能靠 `loop step --payload`
            # 旁路触达）。缺省关 ⇒ 走既有两遍路径，行为逐位不变。
            given.add(k)
            i += 1
        elif k == "--keep-hold":
            # 方案 A（DEF-20261108-04 §7）：两遍产物保留 hold 行（+ signal/step 列 + 行序对齐），
            # 让 `decisions_final.parquet` 的 sha256 重新可作等价性判据。**缺省关**。
            given.add(k)
            i += 1
        elif k.startswith("-"):
            raise BadArgs(f"未知参数 {k}")
        else:
            raise BadArgs(f"多余的位置参数 {k!r}")

    strategy = strs["--strategy"]
    if not strategy:
        raise BadArgs("backtest 缺少 --strategy <策略文件路径>（python -m strategy --help）")
    strategy = _resolve_strategy_path(strategy)
    start = strs["--start"].replace("-", "")
    end = strs["--end"].replace("-", "")
    # `--end latest`（2026-10-31）：留到判域之后再解析（要知道是哪个域才能查对表）。
    _end_latest = end.lower() == "latest"
    if _end_latest:
        end = ""
    for _v, _n in ((start, "--start"), (end, "--end")):
        if _v and not (len(_v) == 8 and _v.isdigit()):
            raise BadArgs(f"{_n} 须为 8 位日期（YYYYMMDD）或 latest，得到 {_v!r}")
        # 🔴 2026-10-08 review L7-03：8 位数字 ≠ 合法日历日（实测 `--start 20260931`
        # 逃逸成 rc=3 内部错误）⇒ 补日历校验，仍是用户输入错（rc=2）。
        if _v:
            try:
                datetime.strptime(_v, "%Y%m%d")
            except ValueError:
                raise BadArgs(f"{_n} 不是合法日期：{_v!r}") from None
    mode = strs["--mode"] or "full"
    if mode not in ("full", "rolling", "signal"):
        raise BadArgs(f"--mode 须为 full|rolling|signal，得到 {mode!r}")
    # 🔴 DEF-20261022-05（2026-10-22）：`--mode rolling` **只是目录标签**时必须在**跑之前**
    # 就说出来 —— 修前它能过值域校验、产物目录也叫 `_rolling`，与 `--mode full` 行为完全一致，
    # 而"名字"让人以为系统支持滚动验证（生产模式正是据此把 W2 当样本外，产出"定稿 v2"后被撤回）。
    # rc 不动（既有绿 run 不许因此变红），但**每一跑都出声** + 三处文档明写 + 判据钉住文案。
    if mode == "rolling" and ROLLING_IS_LABEL_ONLY:
        print("⚠️ --mode rolling 目前**只是目录标签**：不做滚动/多折回测，"
              "行为与 --mode full 完全一致（管线里没有 rolling 分支）。\n"
              "   要 IS/OOS（样本内选参 / 样本外验证）请用：python -m strategy sweep "
              "--spec <spec.json>（见 .agents\\docs\\回测产物规范.md「★ 模式 rolling」节）。",
              file=sys.stderr, flush=True)
    _msm = strs["--manage-state-mode"]
    if _msm and _msm not in ("trial", "prev"):
        raise BadArgs(f"--manage-state-mode 须为 trial|prev，得到 {_msm!r}")
    # DEF-20261022-13：`--crypto-anchor` 取值 fail-closed（拼错不许静默当缺省 trial 跑）
    _canchor = strs["--crypto-anchor"]
    if _canchor and _canchor not in ("trial", "prev"):
        raise BadArgs(f"--crypto-anchor 须为 trial|prev，得到 {_canchor!r}"
                      f"（trial=缺省，参考态是 capital=1e9 的幻想试跑；"
                      f"prev=上一轮真实态，目标权重/缩量型 manage 必须用这个）")
    um = strs["--universe-mode"]
    if um and um not in ("union", "daily"):
        raise BadArgs(f"--universe-mode 须为 union|daily，得到 {um!r}")

    # ---- 五件套：缺省显式注入（不让引擎缺省静默接管），并记录哪些是 CLI 补的 ----
    # 🔴 **「生效 bars」必须在判域之前定下来**（2026-10-16 P1-3b 回归修）：
    # 缺省数据源现在会读策略 `CONFIG["bars"]`（见下方 pl 组装），而 `_foreign_bars`
    # 原先**只看命令行 `--bars`** ⇒ 不传 `--bars` 时判 False ⇒ 注入 A 股专属
    # `--sell-fill close` ⇒ 加密/期货引擎 fail-closed 拒跑（实测 rc=2）。
    # 与 AGENTS.md 记的「产线改口径、判据只改一半」是同一个坑。
    # 与下方 pl 组装**同源**（都从 CONFIG["bars"] 取）；`BadArgs` 上抛、其余异常回落 lake ——
    # 这条策略（DEF-20261025-06）现在有**唯一实现** = `sources.probe_bars_for_domain`，
    # cli 不再自带第二份（判据 `tests/test_domain_probe_gate.py` §0/§1/§4 钉住）。
    from .loader import load as _load_probe0
    from .sources import probe_bars_for_domain as _probe_bars

    _eff_bars_for_domain = _probe_bars(
        strs["--bars"], lambda: _load_probe0(strategy).config)
    # `--end latest`：现在知道域了 ⇒ 问库里最后一根 bar 的日期（不猜今天、不问 status）。
    if _end_latest:
        end = _resolve_latest_day(_eff_bars_for_domain)
        print(f"— `--end latest` ⇒ 库里最后一根 bar：{end}", file=sys.stderr, flush=True)
    fill_mode = strs["--fill-mode"] or "next_open"
    # 🔴 加密/期货域不吃 `--sell-fill`（引擎 fail-closed：A 股专属旗标）—— 2026-10-07 修加密：
    # 此前 CLI **恒**补缺省 "close" ⇒ `--bars crypto:5m` 的回测一条都跑不起来
    # （实测 `bad_args: --sell-fill 是 A 股专属旗标，不能用于 --market crypto`）。
    # 2026-10-13 期货域同理（`--bars fut:1d` 撞同一堵墙）⇒ 判据扩成"非 A 股一律不注入"。
    # 判**生效值**（命令行为空时 = 策略 CONFIG 声明的数据源），不是只看命令行 ——
    # 回归：不带 --bars 跑 CONFIG 声明了 bars 的加密策略必须 rc=0（否则注入 --sell-fill）
    _foreign_bars = _eff_bars_for_domain.strip().lower().startswith(("crypto", "fut"))
    sell_fill = strs["--sell-fill"] or ("" if _foreign_bars else "close")
    defer_max = int(nums.get("--defer-max", 3.0))
    capital = float(nums.get("--capital", 100000.0))
    converge = int(nums.get("--converge", 4.0))
    if capital <= 0:
        raise BadArgs(f"--capital 须为正，得到 {capital}")
    # 🔴 2026-10-18 修「静默 0 成交」：策略若在 CONFIG["params"] 里声明了 `capital_ref`
    #    （名义本金 —— qty 协议没有账户态，股数只能按它折算），而用户**没显式给 --capital**、
    #    且缺省值与之不匹配 ⇒ **必须显式警告**。
    #    实测（etf_asset_trend）：`capital_ref=1000000` 而缺省 `--capital=100000` ⇒
    #    每笔买入都超资金 ⇒ 成交 0 / 拒单 412，而 CLI 只报「回测完成」+0.00%，**完全看不出原因**。
    #    策略源码里那句注释「须与回测 --capital 一致」没有任何机械守卫。
    _cap_ref = None
    try:      # 与上面 `_eff_bars_for_domain` **同源**（同一 loader.load）
        from .loader import load as _load_cap_ref
        _cap_ref = ((_load_cap_ref(strategy).config or {}).get("params") or {}).get("capital_ref")
    except Exception:                                        # noqa: BLE001
        _cap_ref = None
    if (_cap_ref and "--capital" not in given
            and abs(float(_cap_ref) - capital) > 1e-6):
        print(f"⚠️ 该策略声明了 params.capital_ref={_cap_ref:,.0f}，但 --capital 用的是缺省 "
              f"{capital:,.0f} ⇒ **大概率全拒单（成交 0）**。要复现该策略的历史读数请显式传 "
              f"--capital {_cap_ref:,.0f}（qty 协议没有账户态，股数按名义本金折算）。",
              file=sys.stderr, flush=True)
    if defer_max < 0 or converge < 1:
        raise BadArgs(f"--defer-max 须 ≥0、--converge 须 ≥1（得到 {defer_max} / {converge}）")
    # 🔴 **收敛容差**（DEF-20261022-19 推荐 A，2026-10-27）：缺省 0 = 逐位不变（原口径）。
    #    >0 时按「行数 + 键列逐位 + 数值列相对差 ≤ tol」判稳 —— 给"连续量型 manage"
    #    （`reduce(1-tgt/cur)` / 目标权重差额）一个显式逃生口，**默认路径一个比特都不变**。
    _ctol = float(nums.get("--converge-tol", 0.0))
    if not (0.0 <= _ctol <= 1.0):
        raise BadArgs(f"--converge-tol 须在 [0,1]（相对容差；0=逐位不变），得到 {_ctol}")
    # 权益反馈轮（2026-10-11）：策略声明 CONFIG["sizing_ref"] 时才生效；1 = 关闭（单轮近似口径）。
    _sr_rounds = int(nums.get("--sizing-ref-rounds", 2.0))
    if _sr_rounds < 1:
        raise BadArgs(f"--sizing-ref-rounds 须 ≥1（1 = 关闭反馈轮），得到 {_sr_rounds}")
    cli_defaulted = [n for n, f in (("fill_mode", "--fill-mode"), ("sell_fill", "--sell-fill"),
                                     ("defer_max", "--defer-max"), ("capital", "--capital"),
                                     ("converge", "--converge")) if f not in given
                     and not (n == "sell_fill" and _foreign_bars)]

    # 🔴 **数据源缺省要读策略自己的 CONFIG["bars"]**（2026-10-16 生产模式验收 P1-3 修）：
    # 原先恒 `strs["--bars"] or "lake"` ⇒ 策略在 CONFIG 里声明的数据源（如
    # `"bars": "crypto:1d"`）**被 CLI 静默忽略**：加密策略拿到 A 股 lake 路径 ⇒ rc=2
    # 「bars="lake" 要求策略 CONFIG 声明 fin_sql」——交付的策略文件**自己跑不起来**，
    # 接手的人第一步就撞（只有显式 `--bars` 才对）。`--bars` 仍优先。
    # ⚠️ 值已在上面**为判域提前解析**成 `_eff_bars_for_domain`（单一来源，别再造第二个探测）。
    _bars_default = _eff_bars_for_domain or "lake"
    pl: dict[str, Any] = {
        "strategy": strategy, "bars": strs["--bars"] or _bars_default,
        "fill_mode": fill_mode, "sell_fill": sell_fill, "defer_max": defer_max,
        "capital": capital, "converge": converge, "mode": mode,
    }
    pl["sizing_ref_rounds"] = _sr_rounds
    # 🔴 **P3 段间编排的正式入口**（DEF-20261111-04，2026-11-11）：修复前 `account_loop`
    # 只有 `pipeline.py` 的 `pl.get("account_loop")` 一个判据，而 `cli._backtest` 的 30 余个
    # `pl[...]` 里**没有它** ⇒ 唯一触达路径是未文档化的 `loop step --payload
    # '{"strategy":…,"bars":…,"account_loop":true}'`（属偶然旁路，`--help`/CLI清单/技能都没写）。
    # 现口径：`--account-loop` 显式 opt-in（缺省关 ⇒ 既有两遍路径逐位不变）；
    # 段数 `--account-loop-segments N`（缺省 4，与 pipeline 的 `pl.get(...,4)` 同源）。
    _al_seg = int(nums.get("--account-loop-segments", 4.0))
    if _al_seg < 1:
        raise BadArgs(f"--account-loop-segments 须 ≥1，得到 {_al_seg}")
    if "--account-loop" in given or "--account-loop-segments" in given:
        # 给了段数但没开开关 = "以为开了"⇒ fail-closed（不许静默无效，DEF-20261026-07 同纪律）
        if "--account-loop" not in given:
            raise BadArgs("--account-loop-segments 须与 --account-loop 一起用"
                          "（只给段数不会打开段间编排）")
        pl["account_loop"] = True
        pl["account_loop_segments"] = _al_seg
    if start:
        pl["start"] = start
    if end:
        pl["end"] = end
    if strs["--bars-intraday"]:
        # 双快照：日线信号 + 分钟成交/出场（2026-10-11）。取值同 pipeline：
        # lake[:5min|:15min|:30min] 或显式 parquet 快照路径。
        pl["bars_intraday"] = strs["--bars-intraday"]
    if _ctol > 0.0:
        # 只在**显式给了**才进 pl：pl 会进产物/回显，缺省值不该凭空多出一个键。
        pl["converge_tol"] = _ctol
    if strs["--pool"]:
        pl["universe"] = [s.strip() for s in strs["--pool"].split(",") if s.strip()]
    if um:
        pl["universe_mode"] = um
    if _msm:
        pl["manage_state_mode"] = _msm      # manage 参考态模式（目标仓位原语需要 prev）
    if _canchor:
        # 🔴 **不许静默忽略**：A股/ETF（直连式域）根本不读 `crypto_anchor`，传了等于没传
        # ⇒ 在这里 fail-closed 并指路到对应的开关（与"缺数据不许用 0 糊"同一条纪律）。
        from .sources import resolve_domain as _resolve_domain
        _dom = _resolve_domain(_eff_bars_for_domain)
        _akeys = tuple(getattr(_dom, "anchor_pl_keys", ()) or ())
        if "crypto_anchor" not in _akeys:
            raise BadArgs(
                f"--crypto-anchor 只对**锚点式域**（加密/期货，pl 键 crypto_anchor）生效；"
                f"当前生效数据源是 {_eff_bars_for_domain!r}"
                f"（域={getattr(_dom, 'key', None) or '显式快照/未注册'}）⇒ 传了也不会被读。"
                f"A股/ETF 请用 `--manage-state-mode prev`（目标仓位原语的参考态开关）")
        pl["crypto_anchor"] = _canchor    # 锚点模式（加密；期货域把该键作为次优先声明）
    if strs["--ind"]:
        # 🔴 2026-10-08 review L7-03：此前只判非空不判存在 ⇒ 路径写错逃逸成
        # `rc=3 error: FileNotFoundError`（内部错误），而这是**用户输入错**（rc=2）。
        if not os.path.exists(strs["--ind"]):
            raise BadArgs(f"--ind 指向的文件不存在：{strs['--ind']}")
        pl["ind"] = strs["--ind"]
    if strs["--emit-state"]:
        # 状态三件套输出目录（manage 契约）：三域通用，引擎侧落 trades/positions/equity。
        pl["emit_state"] = strs["--emit-state"]
    if "--max-positions" in nums:
        pl["max_positions"] = int(nums["--max-positions"])
    # ---------- 加密：杠杆/强平口径（2026-10-23，杠杆体系 P0/P1/P2）----------
    # **加密专属**：先在 CLI 侧 fail-closed 拦一次（异域传了就是错用法），
    # 再交给管线（pipeline 侧还有一道同源守卫，两层都拦是因为 CLI 可能被别的入口绕过）。
    _crypto_flags_given = [k for k in (
        "--leverage", "--liq-fee-rate", "--maint-tiers", "--exit-fill",
        "--taker-rate", "--maker-rate", "--slippage",
        "--notional-lev", "--leverage-brackets", "--symbol-filters",
        "--liq-fee-fallback", "--liq-partial-buffer", "--liq-partial", "--liq-trigger",
        "--liq-order", "--liq-vs-fill-order", "--violent-bar-threshold",
    ) if k in given]
    if _crypto_flags_given:
        # 🔴 DEF-20261025-06：判域**结果**不变（仍是 `resolve_domain(bars)` 单一来源），
        # 只有**文案**按真因分叉 —— 策略 CONFIG.market=crypto 而 bars 落到别的域时，
        # 要改的是 `--bars`/`CONFIG.bars`，不是 `--market`/`--taker-rate`
        # （出单现场为此多花两轮；原文案还顺带把锅甩给 universe 里的标的）。
        from .sources import crypto_flags_domain_error as _cfde
        try:
            _mk = str((_load_probe0(strategy).config or {}).get("market") or "")
        except BadArgs:
            raise           # 策略自身的校验错（非法 universe 符号等）照旧上抛
        except Exception:   # noqa: BLE001
            _mk = ""
        _dmsg = _cfde(_eff_bars_for_domain or "lake", _mk, _crypto_flags_given)
        if _dmsg:
            raise BadArgs(_dmsg)
    for _flag, _pk in (("--leverage", "leverage"), ("--liq-fee-rate", "liq_fee_rate"),
                       ("--maint-tiers", "maint_tiers"), ("--exit-fill", "exit_fill")):
        if strs[_flag]:
            pl[_pk] = strs[_flag]
    if strs["--notional-lev"]:
        # 🔴 2026-11-02 移除（老板裁决 A）：它不是杠杆，是 weight 的乘数（混淆来源之一）
        raise BadArgs(
            "--notional-lev 已于 2026-11-02 **移除**：它不是杠杆，是 `weight` 的乘数。"
            "  要放大名义：① `weight` 直接写目标倍数；② 或 `frac` + `leverage`"
            "（保证金 = 权益 × frac，名义 = 保证金 × 杠杆）。")
    for _flag, _pk in (("--taker-rate", "taker_rate"), ("--maker-rate", "maker_rate"),
                       ("--slippage", "slippage"),
                       ("--max-gross-ratio", "max_gross_ratio"),
                       ("--max-margin-ratio", "max_margin_ratio"),
                       ("--liq-partial-buffer", "liq_partial_buffer")):
        if strs[_flag]:
            try:
                pl[_pk] = float(strs[_flag])
            except ValueError:
                raise BadArgs(f"{_flag} 须为数字，得到 {strs[_flag]!r}") from None
            if _pk in ("max_gross_ratio", "max_margin_ratio") and not (pl[_pk] > 0):
                raise BadArgs(f"{_flag} 须为正数（倍数），得到 {pl[_pk]:g}")
    if "--liq-partial" in given:
        pl["liq_partial"] = True
    if "--manage-once" in given:
        pl["manage_once"] = True      # 单轮 manage（DEF-20261023-04 ②，见 pipeline.manage_once_guard）
    if "--keep-hold" in given:
        pl["keep_hold"] = True        # 方案 A（DEF-20261108-04 §7）：两遍产物保留 hold 行
    if strs["--liq-fee-fallback"]:
        pl["liq_fee_fallback"] = strs["--liq-fee-fallback"]
    if strs["--liq-trigger"]:
        pl["liq_trigger"] = strs["--liq-trigger"]
    # DEF-20261024-02：两个拼法进同一个 pl 键（引擎侧也是同一个参数）；
    # 同时给两个且不一致 ⇒ 拒（避免"后写的静默赢"）。
    _lo = strs["--liq-order"] or strs["--liq-vs-fill-order"]
    if strs["--liq-order"] and strs["--liq-vs-fill-order"] \
            and strs["--liq-order"] != strs["--liq-vs-fill-order"]:
        raise BadArgs(f"--liq-order 与 --liq-vs-fill-order 是同一个参数的两种写法，"
                      f"取值却不一致（{strs['--liq-order']!r} vs "
                      f"{strs['--liq-vs-fill-order']!r}）")
    if _lo:
        pl["liq_order"] = _lo
    if strs["--violent-bar-threshold"]:
        try:
            _vbt = float(strs["--violent-bar-threshold"])
        except ValueError:
            raise BadArgs(f"--violent-bar-threshold 须为数字，"
                          f"得到 {strs['--violent-bar-threshold']!r}") from None
        if not (0.0 <= _vbt < 1.0):
            raise BadArgs(f"--violent-bar-threshold 须在 [0,1)（振幅占比），得到 {_vbt}")
        pl["violent_bar_threshold"] = _vbt
    for _flag, _pk in (("--leverage-brackets", "leverage_brackets"),
                       ("--symbol-filters", "symbol_filters")):
        if strs[_flag]:
            if not os.path.exists(strs[_flag]):
                raise BadArgs(f"{_flag} 指向的文件不存在：{strs[_flag]}")
            pl[_pk] = strs[_flag]
    if strs["--params-file"]:
        # 🔴 2026-10-08 review L7-03：open/json 失败此前是裸异常 ⇒ rc=3；
        # 与 `--params` 的 JSONDecodeError（rc=2）**同一功能两个入口分级不一致**。
        try:
            with open(strs["--params-file"], encoding="utf-8") as f:
                pl["params_override"] = json.load(f)
        except OSError as e:
            raise BadArgs(f"--params-file 读不到：{strs['--params-file']}（{e}）") from None
        except json.JSONDecodeError as e:
            raise BadArgs(f"--params-file 不是合法 JSON：{e}") from None
    elif strs["--params"]:
        try:
            pl["params_override"] = json.loads(strs["--params"])
        except json.JSONDecodeError as e:
            raise BadArgs(f"--params 不是合法 JSON：{e}") from None
    # 🔴 2026-10-08 review L7-04：把「哪些走的是 CLI 缺省」带进管线，让**产物**（run.json/metrics.json）
    # 也能回答这个问题 —— 修复前它只活在 stdout/--json 里，而 pipeline 只在 `pl.get(x) is None`
    # 时才记 defaults_applied，CLI 把五件套**显式**注入 ⇒ 产物里恒 `[]`（反向声称"没用到缺省"）。
    pl["cli_defaulted"] = list(cli_defaulted)

    # ---- 中间产物目录（bars/ind/decisions/manage_state 都在这；默认进工作区，不污染库根）----
    out_dir = strs["--out-dir"]
    if not out_dir:
        _name = os.path.splitext(os.path.basename(strategy))[0]
        # 🔴 DEF-20261022-15（2026-10-23 修）：**缺一个分隔符**把两段拼成了单段
        # `"回测runs"` ⇒ 一个直接落在**工作区根**、每跑一次 +1 个目录的垃圾区
        # （实测 1,619 个目录 / 76 GB，且 `ls 工作区` 第一屏被它挤掉）。
        # 口径 = 一任务一层：`工作区\回测\runs\<策略文件名>_<时刻>\`（**约定的临时 run 目录**，
        # 与正式交付目录 `报告\回测\<策略>\<run>\` 是两回事，别混 —— 后者才进 metrics 的
        # `artifact_dir`/`run_dir`）。
        # 🔴 缺省 run 根走 `runs_lifecycle.runs_root()`（2026-10-28）：
        #    它认 `ADATA_RUNS_ROOT`（测试/临时改道用）。原先这里**直接**用 `_REPO_ROOT` 拼，
        #    绕过那一层 ⇒ 环境变量只对一半路径有效（测试仍漏 1 个目录写进生产中间件区，
        #    被新加的「中间件区未被污染」守卫当场抓到）。
        #    口径仍是「一任务一层」：`工作区\回测\runs\<策略>_<时刻>\`。
        from . import runs_lifecycle as _rl_out                      # noqa: PLC0415

        out_dir = _unique_run_dir(_rl_out.runs_root(), _name,
                                  time.strftime('%Y%m%d_%H%M%S'))
    pl["out_dir"] = out_dir
    if "--no-report" in given:
        pl["report_root"] = None            # 显式跳过产物区（实验/调参用）
    elif strs["--report-root"]:
        pl["report_root"] = strs["--report-root"]
    # 都不给 → 不设该键，reports 用 DEFAULT_ROOT（E:\A-data\报告\回测）
    if "--keep-inputs" in given:
        # DEF-20261026-17：显式保留 run 目录里可重建的大中间件（缺省删，见 pipeline._prune_run_inputs）
        pl["keep_inputs"] = True

    from .pipeline import run_backtest_pipeline
    t0 = time.time()
    res = run_backtest_pipeline(pl)
    elapsed = time.time() - t0

    # 新块（window_perf / benchmarks / funnel）由产物层算并落 metrics.json；
    # 这里**读回产物**而不是复算 —— 人读/JSON 展示的就是磁盘上那一份，口径不会二次分裂。
    run_dir = res.get("run_dir")
    wp = bench = funnel = sr_meta = None
    if run_dir and os.path.exists(os.path.join(run_dir, "metrics.json")):
        try:
            with open(os.path.join(run_dir, "metrics.json"), encoding="utf-8") as f:
                _m = json.load(f)
            wp, bench, funnel = _m.get("window_perf"), _m.get("benchmarks"), _m.get("funnel")
            # 权益反馈轮（2026-10-11）：机制在管线里跑完后由 _patch_sizing_ref 回填产物 ⇒
            # 这里同样**读回**（机器接口必须看得见"目标金额是按哪一轮权益算的"）。
            sr_meta = _m.get("sizing_ref")
        except Exception:                    # noqa: BLE001 —— 读回失败不阻断回测结果
            pass

    # ---- 产物治理后置钩子（DEF-20261026-16 / DEF-20261026-15 / DEF-20261022-15）----
    # 顺序固定：先缓存（要读 `inputs/` 实体）→ 再写 marker（要把缓存结果记进去）→ 最后出回收计划。
    gov = _post_run_governance(res=res, pl=pl, out_dir=out_dir, strategy=strategy, mode=mode)

    data = {
        "strategy": strategy,
        # 🔴 DEF-20261023-01（2026-10-23）：`strategy_name` **统一为 `CONFIG.name`**（= 产物目录名）。
        # 旧值是**文件名 stem** —— 那正是本缺陷的病灶：变体复制过来沿用原名时，横幅报的是文件名、
        # 产物却落进原策略目录，两边语义不一致谁也看不出来。唯一消费方是本文件的人读横幅
        # （全仓 grep 无脚本解析该键）；旧值保留为新键 `strategy_stem`，不丢信息。
        "strategy_name": res.get("strategy_name") or os.path.splitext(os.path.basename(strategy))[0],
        "strategy_stem": res.get("strategy_stem") or os.path.splitext(os.path.basename(strategy))[0],
        # 溯源三件（DEF-20261022-15）：`strategy_file`=源策略文件绝对路径、
        # `artifact_dir`=正式交付目录（=`run_dir`，可直接定位 benchmark_curve.csv）。
        # 与 metrics.json / run.json 的同名键**同值同源**（pipeline 的同一个 trace dict）。
        "strategy_file": res.get("strategy_file") or os.path.abspath(strategy),
        "artifact_dir": res.get("artifact_dir") or run_dir,
        "strategy_name_mismatch": res.get("strategy_name_mismatch"),
        "universe": pl.get("universe"), "start": res.get("start") or start or None,
        "end": res.get("end") or end or None, "mode": mode,
        "out_dir": out_dir, "run_dir": run_dir, "seconds": round(elapsed, 2),
        "perf": res.get("perf"), "window_perf": wp, "stats": res.get("stats"),
        "manage": res.get("manage"), "benchmarks": bench, "funnel": funnel,
        # 🔴 **加密口径块必须进机器接口**（2026-10-16 生产模式验收 P1-2 修）：
        # pipeline 早就在结果里带 `crypto`（单遍 L866 / 两遍 L1091），`metrics.json` 里也有，
        # 但 CLI 的 `--json` envelope **没透传** ⇒ 走 CLI 的人拿不到
        # `funding_mode` / `funding_paid` / `liq_fee_source` / `maint_tiers` /
        # `funding_interval_mode` 这些**口径守门字段**，只能去翻磁盘上的 metrics.json
        # —— 而文档与 AGENTS.md 明确要求"跨 run 比年化前先看这三个字段"。
        # ⇒ 与"不静默降级"同源：口径字段在**任何**消费路径上都拿得到。
        "crypto": res.get("crypto"),
        # 🔴 **期货块同样必须进机器接口**（DEF-20261110-60 暴露）：pipeline 早就透传
        # `fut`（成本 + `unmodeled`，F-3 修的），但 CLI 这份白名单字典**漏了它** ⇒
        # `--json` 消费方拿不到 `fut.unmodeled`（"产物里有、CLI 拿不到"第二次踩）。
        "fut": res.get("fut"),
        # 维持保证金档位表的**环境与 caveat**（DEF-20261110-81）：`testnet` ⇒ 档位可能≠live，
        # 消费侧不必翻 `scripts\v2\元数据\crypto\mmr_tiers_binance.json` 的 `_meta` 了。
        "maint_tiers_env": res.get("maint_tiers_env"),
        # **未建模清单**（DEF-20261110-59，2026-11-11）：A股/ETF 从无到有（期货/加密各有
        # 自己的 `fut` / `crypto.costs` 块）。这份 `data` 是 **CLI 侧的白名单字典** ——
        # 不透传 = 引擎/pipeline 报了也拿不到（与上面 `crypto` 同一个坑：口径字段必须在
        # **任何**消费路径上都拿得到）。
        "unmodeled": res.get("unmodeled"),
        # 未建模滑点暴露度（DEF-20261024-02）：与 metrics.json 的 `fill_slippage_exposure`
        # 同源；此前 `--json` 没透传（同一类"产物有、CLI 拿不到"）。
        "fill_slippage_exposure": res.get("fill_slippage_exposure"),
        "sizing_ref": sr_meta or res.get("sizing_ref"),
        "effective_params": res.get("effective_params"),
        "cli_defaulted": cli_defaulted,
        "report_error": res.get("report_error"),
        # 产物治理（三件，纯新增键；`--json` 里可直接判读，人读在 `runs scan` 里看全量）
        "governance": gov,
    }
    if strs["--json-out"]:
        # 纯 JSON 信封落文件（2026-10-31）：与 `--json` 的 stdout 输出**同源同内容**，
        # 只是不带进度条/横幅 ⇒ 调用方 `json.load()` 一次到位。
        _p = Path(strs["--json-out"])
        try:
            _p.parent.mkdir(parents=True, exist_ok=True)
            _p.write_text(json.dumps({"schema": SCHEMA, "ok": True, "command": cmd, "data": data},
                                     ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError as e:
            raise BadArgs(f"--json-out 写不进去：{_p}（{e}）") from None
        print(f"— 信封已落盘：{_p}", file=sys.stderr, flush=True)
    _ok(cmd, data, as_json)
    return 0

def _diagnose(args: list[str], cmd: str, as_json: bool) -> int:
    r"""回测结果异常的**四步归因**（2026-10-11；方法正本 backtest-cli\references\回测与产物.md §7）。

    只读产物、不重跑回测：持仓结构（含僵尸长尾）/ 逐日残差 top-N + 逐年 / 权益极值 /
    权重结构（top1·top3·HHI·持仓比，需 bars）。人机双接口：默认人读，`--json` 出 envelope。
    """
    run = ""
    bars = ""
    top, zombie = 10, 40
    i = 0
    while i < len(args):
        k = args[i]
        if k in ("--run", "--bars"):
            v = args[i + 1] if i + 1 < len(args) else ""
            if k == "--run":
                run = v
            else:
                bars = v
            i += 2
        elif k in ("--top", "--zombie-days"):
            try:
                v = int(args[i + 1])
            except (IndexError, ValueError):
                raise BadArgs(f"{k} 须为整数") from None
            if k == "--top":
                top = v
            else:
                zombie = v
            i += 2
        elif k == "--self-test":
            from .diagnose import _self_test
            return _self_test()
        else:
            raise BadArgs(f"未知参数 {k}")
    if not run:
        raise BadArgs("diagnose 缺少 --run <run目录>（python -m strategy --help）")
    from .diagnose import diagnose
    try:
        r = diagnose(run, bars=bars or None, top=top, zombie_days=zombie)
    except FileNotFoundError as e:
        raise BadArgs(str(e)) from None
    if as_json:
        _ok(cmd, r, True)
        return 0
    m, h, rs, ex, w = r["meta"], r["holdings"], r["residual"], r["equity"], r["weights"]
    print(f"归因：{r['run_dir']}")
    print(f"  策略 {m.get('strategy')} | {m.get('start')}~{m.get('end')} | {m.get('fill_mode')} | capital={m.get('capital')}")
    st = m.get("stats") or {}
    print(f"  成交 {st.get('trades')} / 拒单 {st.get('rejects')} | 期末权益 {st.get('equity_final')}")
    print(f"① 持仓：交易过 {h['codes_traded']} 只 | 并发峰值 {h['peak_concurrent']} | 平仓 {h['closed']} 笔 | "
          f"期末未平 {h['open']} | 持有期 p50 {h['hold_p50']}d / p90 {h['hold_p90']}d / max {h['hold_max']}d")
    print(f"   **持仓 vs 信号**：orphan（持仓但当日 signal=0）**{h['orphan_days']} 个持仓日**"
          + (f"，涉及 {len(h['orphan_codes'])} 只（{h['orphan_codes'][:3]}）" if h["orphan_codes"] else "")
          + ("  ⇒ 干净（边沿正常）" if h["orphan_days"] == 0
             else ("  ⇒ 基本干净（≤2 个持仓日，多为拒单/停牌推迟）" if h["orphan_days"] <= 2
                   else "  ⇒ **异常**：卖出边沿未产生或卖出被拒（僵尸持仓特征，见 NOTES §六.3）")))
    print(f"② 逐日残差（vs {rs['bench_col']}）：{rs['days']} 天 | 残差累计 {rs['resid_sum']*100:+.2f}% | top{len(rs['top'])}：")
    for t in rs["top"][:5]:
        print(f"     · {t['date']} 组合 {t['port']*100:+.2f}% vs 基准 {t['bench']*100:+.2f}% ⇒ **{t['resid']*100:+.2f}%**")
    print("   逐年（组合 / 基准 / 残差）：")
    for y, a in rs["by_year"].items():
        print(f"     {y}  {a['port']*100:+7.2f}% / {a['bench']*100:+7.2f}% / {a['resid']*100:+6.2f}%")
    print(f"③ 权益极值：最差日 {ex['worst'][0]['date']} {ex['worst'][0]['ret']*100:+.2f}% | "
          f"最好日 {ex['best'][0]['date']} {ex['best'][0]['ret']*100:+.2f}%")
    if w:
        print(f"④ 权重（{w['days']} 天）：top1 {w['top1_avg']:.3f} | top3 {w['top3_avg']:.3f} | "
              f"HHI {w['hhi_avg']:.3f} | 持仓比 {w['invested_avg']:.3f}")
    else:
        print("④ 权重：跳过（未找到 bars —— 传 --bars 或确认 metrics.json 的 out_dir 下 inputs/bars.day.parquet）")
    return 0

def _resolve_latest_day(bars_spec: str) -> str:
    """`--end latest` → **库里最后一根 bar 的日期**（YYYYMMDD）。

    为什么要有（2026-10-31）：老板说"回测到数据库最新"是**最常见的问法**，而研发现场
    （会话 session-e4e0ac81）为了确定这个日期花了 **5 步 / 92 秒**（`date` 两条命令、
    `crypto status --json` + 人读表各跑一遍 —— 且 `crypto status` 因 **1d 节** stale 返回 rc=1，
    真正要的 **5m 节**却是好的，容易误判成"数据不新鲜、不能出评估"）。

    口径：直接问**管线要读的那张表**（不是问 status、不是猜今天），A股/加密/期货各一条 MAX 查询，
    实测 0.11~1.1s。查不到（域不支持）⇒ BadArgs 而不是猜一个日期（不静默降级）。
    """
    from . import dblink                                       # noqa: PLC0415
    from .sources import resolve_domain                        # noqa: PLC0415

    dom = resolve_domain(bars_spec)
    key = getattr(dom, "key", None)
    freq = None
    if getattr(dom, "freq_of", None) is not None:
        try:
            freq = dom.freq_of(bars_spec)
        except Exception:                                      # noqa: BLE001 —— 域自己解析不了就用缺省
            freq = None
    import duckdb                                              # noqa: PLC0415
    con = duckdb.connect()
    try:
        con.execute("SET autoinstall_known_extensions = false")
        con.execute("SET autoload_known_extensions = false")
        if key == "crypto":
            dblink.attach_crypto(con)
            row = con.execute("SELECT max(CAST(ts AS DATE)) FROM crypto.kline WHERE freq = ?",
                              [freq or "5m"]).fetchone()
        elif key in ("ashare", "lake"):
            dblink.attach_biz(con)
            row = con.execute("SELECT max(CAST(trade_date AS DATE)) FROM biz.day_adj").fetchone()
        elif key == "fut":
            dblink.attach_fut(con)
            row = con.execute("SELECT max(CAST(ts AS DATE)) FROM fut.fut_kline").fetchone()
        else:
            raise BadArgs(
                f"`--end latest` 目前只支持 crypto / ashare(lake) / fut 三个域（当前数据源 "
                f"{bars_spec!r} → 域 {key!r}）；这个域请显式给 `--end YYYYMMDD`"
                f"（不猜日期：猜错会让窗口悄悄少一天）")
        d = row[0] if row else None
        if d is None:
            raise BadArgs(f"`--end latest` 在域 {key!r} 上查不到任何 bar（库空或数据源未接）")
    finally:
        con.close()
    return d.strftime("%Y%m%d") if hasattr(d, "strftime") else str(d).replace("-", "")[:8]


def _verdict(args: list[str], cmd: str, as_json: bool) -> int:
    r"""一次回测的**交付读数**（2026-10-31 立项；口径正本 `apps\strategy\verdict.py`）。

    为什么要有：老板「我要回测，你就跑回测，然后给我回测结果」—— 实测交付一次要走
    42 步/8.9 分钟，其中 8 步是在**手写脚本算基准/alpha/IR/分季度**（AGENTS.md 的合格线
    必须给 beta 中性化 alpha，而系统没有这个口径的实现）。本子命令把读数一次算完：
    交付五要素 + 老板三条线的判定 + 没验证项清单。

    用法：
        python -m strategy verdict --run <run目录> [--btc-symbol BTCUSDT|--no-btc]
                                   [--md <输出.md>] [--json] [--json-out <envelope.json>]

    只读产物（不重跑、不写库）；退出码 0 = 读数算出（**px 不合格不是 rc=1** —— 判定在
    `data.verdict` 里），1 = 产物缺件/口径不可算，2 = 参数错。
    """
    run = ""
    md_out = ""
    json_out = ""
    btc: str | None = DEFAULT_BTC_SYMBOL
    i = 0
    while i < len(args):
        k = args[i]
        if k in ("--run", "--md", "--btc-symbol", "--json-out"):
            v = args[i + 1] if i + 1 < len(args) else ""
            if k == "--run":
                run = v
            elif k == "--md":
                md_out = v
            elif k == "--json-out":
                json_out = v
            else:
                btc = v or DEFAULT_BTC_SYMBOL
            i += 2
        elif k == "--no-btc":
            btc = None
            i += 1
        else:
            raise BadArgs(f"未知参数 {k}")
    if not run:
        raise BadArgs("verdict 缺少 --run <run 目录>（产物区 `报告\\回测\\<策略>\\<run_id>\\`；"
                      "`app strategy runs list` 可检索）")

    from .verdict import compute, render_markdown
    v = compute(run, btc_symbol=btc)

    if json_out:
        # 与 `backtest --json-out` 同约：**纯 JSON、可直接 json.load**，不带进度条/横幅。
        p = Path(json_out)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"schema": SCHEMA, "ok": True, "command": cmd, "data": v},
                                ensure_ascii=False, indent=1), encoding="utf-8")
    if md_out:
        p = Path(md_out)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(render_markdown(v), encoding="utf-8")

    if as_json:
        _ok(cmd, v, True)
        return 0

    r, wp, ln, bc, dd = v["run"], v["perf_window"], v["lines"], v["benchmarks"], v["drawdown"]
    x = lambda val, nd=2: "—" if val is None else f"{val * 100:+.{nd}f}%"      # noqa: E731
    n = lambda val, nd=3: "—" if val is None else f"{val:.{nd}f}"             # noqa: E731
    print(f"回测交付读数：{r.get('strategy_name')}  [{v['verdict']}]")
    print(f"  run  {r['dir']}")
    print(f"  {r['first_day']} → {r['last_day']}（{r['days']} 天，年化 {n(r['annual_days'], 0)} 天口径）"
          f" | bars={r.get('bars')} | fill_mode={r.get('fill_mode')} | capital={r.get('capital'):,.0f}")
    print(f"  水位 {r.get('watermark')} | 策略指纹 {str(r.get('strategy_sha256'))[:12]}… | "
          f"信号 {r.get('signal_seconds')}s"
          # 保证金模式（2026-11-02 P4）：回测只建模逐仓，交付必须写出来
          + (f" | 保证金模式 {r['margin_mode']}" if r.get("margin_mode") else ""))
    print(f"  绩效 {x(wp.get('total_return'))} | 年化 {x(wp.get('annualized_arith'))}/"
          f"{x(wp.get('annualized_geom'))} | 夏普 {n(wp.get('sharpe'))} | "
          f"MDD {x(-abs(wp.get('max_drawdown') or 0))} | 日波动 {x(wp.get('daily_vol'))}")
    print(f"  回撤 {dd['peak']} → {dd['trough']}（{x(-dd['mdd'])}），修复 {dd.get('recover') or '未修复'}")
    print("  基准 / 超额 / beta / alpha（β 中性，年化）：")
    for k2, b in bc.items():
        print(f"    {k2:26s} 收益 {x(b['total']):>9s} | 超额(同基期) {b['excess_window_pp']:+7.2f}pp"
              f" | beta {b['beta_of_strat']:.3f} | alpha {x(b['alpha_ann_beta_neutral']):>9s} "
              f"(t={b['alpha_t']:.2f}) | IR {b['ir']:.2f}")
    print(f"  合格线（老板定的）：夏普 {n(wp.get('sharpe'))} ≥ {ln['sharpe']['min']:.2f} "
          f"{'✓' if ln['sharpe']['pass'] else '✗'} | MDD ≤ {ln['mdd']['max']*100:.2f}% "
          f"{'✓' if ln['mdd']['pass'] else '✗'} | "
          + " | ".join(f"alpha 对{k2} ≥ {ln['alpha']['min']*100:.2f}% "
                       f"{'✓' if val['pass'] else '✗'}" for k2, val in ln["alpha"]["by_ref"].items())
          + f" ⇒ **{v['verdict']}**")
    print("  季度：" + " · ".join(f"{k2} {x(val['strat'])}" for k2, val in v["quarterly"].items()))
    cc = v.get("concentration") or {}
    if cc:
        print(f"  反方证据：最好一天 {cc['best_day']['date']} {x(cc['best_day']['ret'])} | "
              f"top5 合计 {cc['top5_sum_pp']:+.2f}pp"
              + ("（**> 全期收益**）" if cc["top5_over_total"] else "")
              + f" | 末日 {cc['last_day']['date']} {x(cc['last_day']['ret'])}"
              + (f"（占全期 {cc['last_day_share_of_total']*100:.0f}%）"
                 if cc.get("last_day_share_of_total") is not None else ""))
    cs = v["costs"]
    print(f"  成本：手续费 {n(cs.get('total_fees'), 0)}（{x(cs.get('fees_pct_capital'))}）"
          f" / 资金费{cs.get('funding_net_label')} {n(abs(cs.get('funding_net_usdt') or 0.0), 0)} | "
          f"成交 {cs.get('trades')} 笔 / "
          f"胜率 {x(cs.get('win_rate'), 1)}")
    print("  没验证（别当已验证）：")
    for c in v["caveats"]:
        print(f"    - {c}")
    if md_out:
        print(f"  报告：{md_out}")
    if json_out:
        print(f"  信封：{json_out}")
    return 0


def _review(args: list[str], cmd: str, as_json: bool) -> int:
    r"""**交易复盘**：逐轮盘内路径 + 分层统计（2026-11-03，REQ-20261103-04；口径正本
    `apps\strategy\trade_review.py` 的模块 docstring 与
    `工作区\复盘体系_20261103\设计稿_复盘工具.md`）。

    为什么要有：老板「体系里有回测，但**复盘的功能还很少**」，并要求对"每一轮交易（开仓→平仓）
    内部的实际情况"做分析。系统当时的三块都不覆盖回合层：`verdict` 只有整条权益曲线、
    `apps\live\review.py` 是**信号前瞻**口径（次一交易日开盘入场、T+N 固定出场）、
    `verify.py::regret` 只有 A 股日线 MFE。本子命令补的就是"回合层"。

    REQ-20261103-05（老板 2026-11-03 批）又补了她点名的两个工具缺口：
    ① `review.json.classification.<形态>` = **逐类聚合**（Σ毛利/Σ净额/均净额/持有中位与均/
       兑现率中位/峰值三套分母中位 + 合计行）—— 此前消费者要自己 groupby `roundtrips`；
    ② `review.json.execution` = **执行剖面**（决策/真决策/成交/拒单/执行拒单/不适用/
       拒单原因归并含原文样例/`defer_max` 三处取值判清/截断检测），且每字段标注读自哪个键
       —— 此前要跨 `metrics.json` 手拼。对应判据 `R7`（聚合自洽）/ `R8`（执行剖面恒等式）。

    用法：
        python -m strategy review --run <run目录> [--out DIR] [--precise off|short|all]
                                  [--precise-max-bars N] [--no-write] [--md F] [--json]

    ⚠️ **只读**：run 目录只读、lake 只读；不写 `报告\回测\`、不写 `报告\复盘\`；
    产物缺省落 `报告\交易复盘\<策略>\<run_id>\`（本工具是那个目录的唯一写者）。
    ⚠️ **不做合格判定**：只出描述性读数（合格线属 `verdict` 与老板三条线）。
    """
    run = ""
    out = ""
    md_out = ""
    precise = "short"
    max_bars = 2
    no_write = False
    self_test = False
    i = 0
    while i < len(args):
        k = args[i]
        if k in ("--run", "--out", "--md", "--precise", "--precise-max-bars"):
            v = args[i + 1] if i + 1 < len(args) else ""
            if k == "--run":
                run = v
            elif k == "--out":
                out = v
            elif k == "--md":
                md_out = v
            elif k == "--precise":
                precise = v
            else:
                try:
                    max_bars = int(v)
                except ValueError:
                    raise BadArgs(f"--precise-max-bars 须为整数，得到 {v!r}") from None
                if max_bars < 0:
                    raise BadArgs("--precise-max-bars 不能为负")
            i += 2
        elif k == "--no-write":
            no_write = True
            i += 1
        elif k == "--self-test":
            self_test = True
            i += 1
        else:
            raise BadArgs(f"未知参数 {k}")

    from . import trade_review as tr

    if self_test:
        res = tr.self_test(run or None)
        if as_json:
            _ok(cmd, res, True)
            return 0 if res["ok"] else 1
        print("交易复盘自检（夹具负例，判据必须能变红）：")
        for c in res["cases"]:
            print(f"  [{'✅' if c['ok'] else '❌'}] {c['name']}")
            print(f"        期望 {c['expect']}")
            print(f"        实测 {c['got']}")
        print(f"  夹具目录：{res['tmp']}")
        return 0 if res["ok"] else 1

    if not run:
        raise BadArgs("review 缺少 --run <run 目录>（产物区 `报告\\回测\\<策略>\\<run_id>\\`；"
                      "`app strategy runs list` 可检索）")

    bundle = tr.run(run, precise=precise, precise_max_bars=max_bars)
    rv = bundle["review"]
    if not rv["checks"]["ok"]:
        # fail-closed：判据红 ⇒ **一个字节都不落盘**，并把红在哪说清（不许静默少算）
        bad = rv["checks"]["hard_failures"]
        detail = {k: rv["checks"]["detail"][k] for k in bad}
        msg = (f"交易复盘判据未通过（{','.join(bad)}）⇒ 不落盘。"
               f"详情：{json.dumps(detail, ensure_ascii=False)}")
        return _err(cmd, "checks_failed", msg, as_json, 1)

    paths: dict[str, str] = {}
    if not no_write:
        out_dir = out or tr.default_out_dir(run, tr._read_json(Path(run) / "metrics.json"))
        paths = tr.write_outputs(bundle, out_dir, md_extra=md_out or None)
    elif md_out:
        p = Path(md_out)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(bundle["md"], encoding="utf-8")
        paths = {"md_extra": str(p)}

    if as_json:
        data = dict(rv)
        data["paths"] = paths
        _ok(cmd, data, True)
        return 0

    # ── 人读视图（与 review.md 同源，取最关键的十几行）────────────────────
    cov, ov, rc2, p4 = rv["coverage"], rv["overall"], rv["reconcile"], rv["precision"]
    x = lambda val, nd=2: "—" if val is None else f"{val * 100:+.{nd}f}%"      # noqa: E731
    p = lambda val, nd=2: "—" if val is None else f"{val * 100:.{nd}f}%"       # noqa: E731 —— 比率不带符号
    n = lambda val, nd=0: "—" if val is None else f"{val:,.{nd}f}"            # noqa: E731
    print(f"交易复盘：{rv['run'].get('strategy')}  [{rv['run']['run_id']}]")
    print(f"  回合 {cov['roundtrips']}（已平）+ {cov['open_positions_n']} 笔期末未平（单列，不进分母）"
          f" | 开 {cov['open_n']} / 平 {cov['close_n']}（强平 {cov['liquidation_n']}）"
          f" | 加仓 {cov['adds']} 部分平仓 {cov['partials']}")
    print(f"  胜率 {p(ov['win_rate'], 1)}（{ov['wins']} 胜，扣费后）"
          f" | 毛利胜率 {p(ov['win_rate_gross'], 1)}（metrics {p(rc2['metrics_win_rate'], 1)}）")
    print(f"  毛利 {n(ov['sum_pnl'])} / 净额 {n(ov['sum_pnl_net'])}"
          f" | 盈亏比 {n(ov['payoff_ratio'], 3)} | 每笔期望 {n(ov['expectancy'])}"
          f"（{n(ov['expectancy_r'], 4)} R，占权益 {x(ov['expectancy_eq_pct'])}）")
    print(f"  兑现率中位 {x(ov['capture_median'], 1)} | R 中位 {n(ov['r_multiple'].get('p50'), 3)}"
          f" | 回吐额 Σ(MFE−pnl_net) {n(rv['cross_tables']['giveback_total'])}")
    print("  逐腿：")
    for leg, s in rv["layers"]["by_leg"].items():
        print(f"    {leg:<6} n={s['n']:>4}  胜数 {s['wins']}/{s['wins_gross']}(净/毛利)"
              f"  胜率 {p(s['win_rate'], 1)}  平均净额 {n(s['avg_pnl_net']):>10}"
              f"  盈亏比 {n(s['payoff_ratio'], 2):>6}  期望(R) {n(s['expectancy_r'], 4):>8}"
              f"  兑现率中位 {x(s['capture_median'], 1)}  平均持有 {n(s['avg_hold_bars'], 1)} 根")
    print("  形态八类（级联首命中，合计 = 回合数；Σ净额/兑现率中位 = 逐类聚合，缺口①）：")
    cls_block = rv["classification"]
    for c in cls_block["cascade_order"]:
        cnt = cls_block["counts"][c]
        a = cls_block.get(c) or {}
        print(f"    {c:<20} {cnt:>5}  {p(cls_block['share'][c], 1)}"
              f"  Σ净额 {n(a.get('sum_pnl_net')):>12}  均净额 {n(a.get('mean_pnl_net')):>9}"
              f"  持有中位 {n(a.get('hold_bars_median'), 1):>4} 根"
              f"  兑现率中位 {x(a.get('capture_ratio_median'), 1)}")
    tot = cls_block.get("total") or {}
    print(f"    {'合计':<20} {tot.get('n'):>5}  {p(tot.get('share'), 1)}"
          f"  Σ净额 {n(tot.get('sum_pnl_net')):>12}  均净额 {n(tot.get('mean_pnl_net')):>9}"
          f"  持有中位 {n(tot.get('hold_bars_median'), 1):>4} 根"
          f"  兑现率中位 {x(tot.get('capture_ratio_median'), 1)}")
    # ── 执行剖面（缺口②；与 review.md §⑫ 同源）──────────────────────────────
    ex = rv.get("execution") or {}
    if ex:
        print(f"  执行剖面：status={ex.get('status')}"
              f" | 决策 {n(ex.get('decisions_total'))}（真 {n(ex.get('decisions_real'))}）"
              f" = 成交 {n(ex.get('trades_n'))} + 拒单 {n(ex.get('rejects_n'))}"
              f" | 执行拒单 {n(ex.get('rejects_execution'))}"
              f"（{p(ex.get('execution_reject_rate'), 2)}）"
              f" + 不适用 {n(ex.get('rejects_not_applicable'))}")
        if ex.get("rejects_by_reason"):
            print("    拒单归并：" + " / ".join(
                f"{cat} {n(v.get('n'))}（{v.get('class')}）"
                for cat, v in ex["rejects_by_reason"].items())
                + f"；原始键 {n(ex.get('rejects_by_reason_raw_keys_n'))} 个")
        dm = ex.get("defer_max") or {}
        tr = dm.get("truncation") or {}
        _jv = lambda v: json.dumps(v, ensure_ascii=False)          # noqa: E731 —— JSON 语义（null 不是 None）
        print(f"    截断：defer_max 传入 {_jv(dm.get('metric_top_level'))}"
              f" / 生效 {_jv(dm.get('effective_params'))}（{dm.get('verdict')}）⇒ {tr.get('status')}"
              f"（counter_exists={tr.get('counter_exists')}，"
              f"顺延 {n(tr.get('defer_reject_n'))} / 区间末端 {n(tr.get('boundary_reject_n'))}）")
        if ex.get("status") != "ok":
            print(f"    ⚠️ {ex.get('unavailable_reason')}")
    print(f"  精度：1m 精算 {p4['n_precise_1m']} 回合 / 4h {p4['n_4h']} 回合"
          f"（--precise {p4['mode']}）| 路径先后 {cov['path_order']}")
    unk = cov.get("path_order_unknown_detail") or {}
    if unk.get("n"):
        print(f"    「bar内未知」{unk['n']} 回合（{(unk['share'] or 0) * 100:.2f}%）：{unk['cause']}；"
              f"按腿 {unk['by_leg']}；{unk['fix']}")
    pk = ov.get("peaks") or {}
    if pk:
        print(f"  峰值中位（三套分母，不可互换）：MFE 价格 {p(pk['price']['mfe_median'], 2)}"
              f" / ÷保证金 {p(pk['margin']['mfe_median'], 2)} / 占权益 {p(pk['equity']['mfe_median'], 2)}"
              f"　|　MAE 价格 {p(pk['price']['mae_median'], 2)}"
              f" / ÷保证金 {p(pk['margin']['mae_median'], 2)} / 占权益 {p(pk['equity']['mae_median'], 2)}")
    print(f"  对账：Σpnl {n(rc2['sum_pnl'], 4)} vs metrics {n(rc2['metrics_realized_pnl'], 4)}"
          f"（差 {rc2['pnl_diff']}）| 重建 equity_final {n(rc2['equity_final_rebuilt'], 2)}"
          f" vs 实际 {n(rc2['equity_final_actual'], 2)}（差 {rc2['equity_diff']}）")
    print(f"  判据：{'全绿 ✅' if rv['checks']['ok'] else '红 ❌'}（R1~R8）")
    if paths:
        print(f"  产物：{paths.get('out_dir')}")
        for k in ("roundtrips", "review_json", "review_md", "md_extra"):
            if paths.get(k):
                print(f"    {k:<13} {paths[k]}")
    else:
        print("  产物：（--no-write，未落盘）")
    print("  没验证（别当已验证）：")
    for c in rv["caveats"]:
        print(f"    - {c}")
    return 0


def _gates(args: list[str], cmd: str, as_json: bool) -> int:
    r"""六道闸 checklist 体检（P3.2）：把"方法论判据"变成可跑的判据（缺闸/空实测/机械判据失败都能红）。"""
    strat = ""
    root = ""                                   # 空 ⇒ gates() 用 reports.DEFAULT_ROOT（绝对路径）
    i = 0
    while i < len(args):
        k = args[i]
        if k in ("--strategy", "--report-root"):
            v = args[i + 1] if i + 1 < len(args) else ""
            if k == "--strategy":
                strat = v
            else:
                root = v
            i += 2
        elif k == "--self-test":
            from .gates import _self_test
            return _self_test()
        else:
            raise BadArgs(f"未知参数 {k}")
    if not strat:
        raise BadArgs("gates 缺少 --strategy <策略文件>（python -m strategy --help）")
    strat = _resolve_strategy_path(strat)          # DEF-20261025-03：相对路径同一套解析
    from .gates import gates
    r = gates(strat, report_root=(root or None))
    _rc = 0 if not r["summary"]["fail"] and not r["summary"]["missing"] else 1
    if as_json:
        # ⚠️ 退出码必须与人读路径一致（缺闸/判据不过 ⇒ 1）：否则 `--json` 在 CI 里恒绿
        #（实测踩到：测试断言 rc=1 拿到 0）。
        _ok(cmd, r, True)
        return _rc
    _MARK = {"ok": "[✓]", "thin": "[~]", "fail": "[✗]", "missing": "[ ]"}
    print(f"六道闸体检：{r['strategy']}")
    print(f"  台账 {r['notes']}{'' if r['notes_exists'] else '（**不存在** ⇒ 闸 0~6 全缺留痕）'}")
    for g in sorted(r["gates"]):
        v = r["gates"][g]
        print(f"  {_MARK.get(v['status'], '[?]')} 闸{g} {v['name']}")
        if v["evidence"]:
            print(f"        证据：{v['evidence']}")
        if v["action"]:
            print(f"        ⇒ {v['action']}")
    s = r["summary"]
    print(f"  汇总：ok {s['ok']}/{s['total']}"
          + (f" | 缺行 {s['missing']}" if s["missing"] else "")
          + (f" | 判据不过 {s['fail']}" if s["fail"] else "")
          + (f" | 实测空 {s['thin']}" if s["thin"] else ""))
    return _rc

def _returns(args: list[str], cmd: str, as_json: bool) -> int:
    """returns 子命令：验收 oracle（收益率路径净值）—— 2026-09-30 CLI 审计 P2-7 补 CLI。

    🔴 `--annual-days`（2026-10-02 全项目审查 SP-05 修）：原先**写死走 `metrics(rows)` 的
    缺省 244**，而加密域的口径是 **365**（`sim_core::perf::metrics_with_days`；
    加密引擎 `--json` 报的 `perf.annual_days` 就是 365）。同一份数据用这个 CLI 验收
    加密策略，夏普会差 **√(365/244) ≈ 22%** —— 且报出来的 `annual_days` 字段是 244，
    看上去"有口径标注"，实际是错的。缺省仍是 244（A 股口径不变）。
    """
    opts = {"--bars": "", "--weights": "", "--price-col": "close", "--out": ""}
    initial = 1.0
    annual_days = 244.0                     # A 股缺省；加密传 --annual-days 365
    i = 0
    while i < len(args):
        k = args[i]
        if k in opts:
            opts[k] = _get(args, k, i)
            i += 2
        elif k == "--initial":
            initial = float(_get(args, "--initial", i))
            i += 2
        elif k == "--annual-days":
            annual_days = float(_get(args, "--annual-days", i))
            if not (annual_days > 0):
                raise BadArgs(f"--annual-days 须为正，实际 {annual_days}")
            i += 2
        elif k.startswith("-"):
            raise BadArgs(f"未知参数 {k}")
        else:
            raise BadArgs(f"多余的位置参数 {k!r}")
    missing = [k for k in ("--bars", "--weights") if not opts[k]]
    if missing:
        raise BadArgs("returns 缺少 " + "、".join(missing))
    from .returns_oracle import metrics, nav_from_weights

    rows = nav_from_weights(opts["--bars"], opts["--weights"],
                            price_col=opts["--price-col"], initial=initial)
    if not rows:
        return _err(cmd, "no_data",
                    "收益率路径为空（检查 bars/weights 的 time·ts_code 是否对得上）", as_json, 1)
    m = metrics(rows, annual_days=annual_days)
    out_csv = opts["--out"]
    if out_csv:
        import csv
        os.makedirs(os.path.dirname(out_csv) or ".", exist_ok=True)
        tmp = out_csv + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(["time", "ret", "nav"])
            w.writerows(rows)
        os.replace(tmp, out_csv)
    data = {
        "bars": opts["--bars"], "weights": opts["--weights"],
        "price_col": opts["--price-col"], "initial": initial,
        "rows": len(rows), "start": rows[0][0], "end": rows[-1][0],
        "nav_final": round(rows[-1][2], 6), "metrics": m,
        "out_csv": out_csv or None,
    }
    _ok(cmd, data, as_json)
    return 0


def _snapshot(args: list[str], cmd: str, as_json: bool) -> int:
    """快照导出（**已退役**）：缺省 rc=2 + 替代配方，只有显式 `--i-know` 才真跑。

    ⚠️ **已退役（2026-09-28 直连改造；2026-11-11 收口，DEF-20261110-36）** —— 三处文档
    （backtest-cli / strategy-dev / 已知陷阱）都把它写成"退役机制"，但 CLI 仍作为正常功能
    暴露，且它造的**前复权**基础层与双视图消费侧（后复权信号 + 原始价撮合）口径不一致；
    直连 `fin_sql` 配方在它的连接下也必然失败（视图在另一条连接里）。**新回测请直接用
    `bars="lake"`**。

    两段修复史：
      · 2026-10-01（全项目 review）保留入口但加显式弃用警告 —— 实测不够：警告只进 stderr，
        `--json` 调用方与管道调用方根本看不见，且**照样产出前复权文件**（"静默 degraded"）。
      · 2026-11-11（DEF-20261110-36）改成**默认拒跑**：不带 `--i-know` ⇒ `BadArgs`（rc=2）
        并打印替代配方，**一个文件都不写**；实现模块移入 `_retired/snapshot.py`，
        `--i-know` 是唯一入口（保留"复现历史快照产物"的能力，但必须显式说出口）。
    """
    import sys as _sys
    _dep = ("snapshot 已退役（2026-09-28 直连改造）：回测数据源请直接用 bars=\"lake\" 双视图。"
            "本命令仅用于复现历史快照产物，其基础层是**前复权**、与双视图口径不一致。")
    i_know = "--i-know" in args
    args = [a for a in args if a != "--i-know"]
    if not i_know:
        # rc=2（bad_args）：只打配方，**不碰数据、不产文件** —— 原缺陷是"警告完照跑"。
        raise BadArgs(
            _dep + "\n\n替代配方（生产回测一律走这条）：\n"
                   "  ① 策略文件写 `CONFIG.bars = \"lake\"`（后复权信号 + 原始价撮合双视图）；\n"
                   "  ② 需要财务列写 `CONFIG.fin_sql = \"fin_sql/<名字>.sql\"`（管线按 PIT 现算）；\n"
                   "  ③ `python -m strategy backtest --strategy <文件> --start … --end latest`；\n"
                   "  ④ 确实要复现历史快照产物（前复权基础层）⇒ 显式加 `--i-know`。")
    # 走到这里 = 显式 `--i-know`：仍然在 stderr 留痕（stdout 留给 envelope，不污染机器接口）
    print(f"[deprecated] {_dep}", file=_sys.stderr)
    opts = {"--pool": "", "--start": "", "--end": "", "--out": "",
            "--ind-out": "", "--fin-sql": "", "--manifest": ""}
    limit = 0
    i = 0
    while i < len(args):
        k = args[i]
        if k in opts:
            opts[k] = _get(args, k, i)
            i += 2
        elif k == "--limit":
            limit = int(_get(args, "--limit", i))
            i += 2
        elif k.startswith("-"):
            raise BadArgs(f"未知参数 {k}")
        else:
            raise BadArgs(f"多余的位置参数 {k!r}")
    missing = [k for k in ("--pool", "--start", "--end", "--out") if not opts[k]]
    if missing:
        raise BadArgs(f"snapshot 缺少参数：{', '.join(missing)}")
    from ._retired.snapshot import run_snapshot
    data = run_snapshot(
        spec=[s.strip() for s in opts["--pool"].split(",") if s.strip()],
        start=opts["--start"], end=opts["--end"], out=opts["--out"],
        ind_out=opts["--ind-out"] or None, fin_sql=opts["--fin-sql"] or None,
        limit=limit, manifest_path=opts["--manifest"] or None)
    if isinstance(data, dict):          # 机器接口同步标注退役（见函数 docstring）
        data.setdefault("deprecated", _dep)
        data.setdefault("degraded", True)   # 显式 degraded 标记（不是静默产出）
    _ok(cmd, data, as_json)
    return 0


def _study(args: list[str], cmd: str, as_json: bool) -> int:
    """study 命令组：events（事件研究）/ trades（成交配对）——口径正本 study.py。"""
    if not args:
        raise BadArgs("study 缺少子命令（events/trades）")
    act, rest = args[0], args[1:]
    opts: dict[str, str] = {}
    i = 0
    while i < len(rest):
        k = rest[i]
        if k in ("--bars", "--ind", "--start", "--end", "--windows", "--yoy-min",
                 "--diff-q", "--index", "--out", "--run"):
            opts[k] = _get(rest, k, i)
            i += 2
        elif k.startswith("-"):
            raise BadArgs(f"未知参数 {k}")
        else:
            raise BadArgs(f"多余的位置参数 {k!r}")

    from . import study as S
    if act == "events":
        for need in ("--bars", "--ind", "--start", "--end"):
            if not opts.get(need):
                raise BadArgs(f"study events 缺少 {need}")
        data = S.study_events(
            bars=opts["--bars"], ind=opts["--ind"], start=opts["--start"], end=opts["--end"],
            windows=S._windows_arg(opts.get("--windows", "21,63")),
            yoy_min=float(opts.get("--yoy-min", "0")),
            diff_q=float(opts.get("--diff-q", "0")),
            index_code=opts.get("--index", "000300.SH"),
            out_csv=opts.get("--out"))
    elif act == "trades":
        if not opts.get("--run"):
            raise BadArgs("study trades 缺少 --run <run目录>")
        data = S.study_trades(run_dir=opts["--run"], bars=opts.get("--bars") or None,
                              out_csv=opts.get("--out"))
        data.pop("pairs", None)          # 人读/JSON 不带全量明细（CSV 里有）
    else:
        raise BadArgs(f"未知 study 子命令 {act}（events/trades）")
    _ok(cmd, data, as_json)
    return 0


def _sweep(args: list[str], cmd: str, as_json: bool) -> int:
    r"""参数寻优（sweep）—— 网格扫描 → 平坦区稳健推荐 → 样本外只验证（2026-10-12）。

    移植自 CHESHI optimize/ 并按本仓口径重写（修掉原版平坦区的符号 bug 等，见 sweep.py 头部）；
    单组不落产物区（只留 decisions 可重放），整批落 报告\回测\<策略>\_sweep\<批次>\。
    """
    if args and args[0] == "--self-test":
        from .sweep import _self_test
        return _self_test()
    spec = ""
    limit = 0
    out_root = ""
    dry = no_oos = keep_inputs = False
    i = 0
    while i < len(args):
        k = args[i]
        if k in ("--spec", "--limit", "--out-root"):
            v = _get(args, k, i)
            if k == "--spec":
                spec = v
            elif k == "--out-root":
                out_root = v
            else:
                try:
                    limit = int(v)
                except ValueError:
                    raise BadArgs(f"--limit 须为整数，得到 {v!r}") from None
            i += 2
        elif k == "--dry-run":
            dry = True
            i += 1
        elif k == "--no-oos":
            no_oos = True
            i += 1
        elif k == "--keep-inputs":
            keep_inputs = True
            i += 1
        elif k.startswith("-"):
            raise BadArgs(f"未知参数 {k}")
        else:
            raise BadArgs(f"多余的位置参数 {k!r}")
    if not spec:
        raise BadArgs("sweep 缺少 --spec <spec.json>（python -m strategy --help）")
    from . import sweep as S
    if dry:
        data = S.sweep(spec, dry_run=True)
        data["kind"] = "dry"
        _ok(cmd, data, as_json)
        return 0

    def _prog(done: int, total: int, row: dict) -> None:
        if as_json:
            return
        flag = "✓" if row.get("ok") else "✗"
        m = (row.get("metrics") or {}).get("window_sharpe")
        print(f"  [{done}/{total}] {flag} {_short(row.get('params'))}"
              f"{'' if row.get('ok') else '  ' + str(row.get('error'))[:80]}"
              f"{f'  窗口夏普 {m:.4f}' if isinstance(m, (int, float)) else ''}"
              f"  {row.get('seconds')}s", file=sys.stderr)

    data = S.sweep(spec, limit=limit or None, with_oos=not no_oos,
                   keep_inputs=keep_inputs, out_root=out_root or None, progress=_prog)
    data["kind"] = "result"
    _ok(cmd, data, as_json)
    return 0


def _verify(args: list[str], cmd: str, as_json: bool) -> int:
    r"""后处理验证集（verify）—— 移植自 CHESHI bt/ 工具箱并按本仓口径本地化（2026-10-11）。

    只读产物 + 只读 lake，**不重跑回测**：metrics（扩展指标）/ significance（显著性）/
    regret（后悔交易）/ turnover（换手容量）。口径与本地化差异见 verify.py 模块 docstring。
    """
    if args and args[0] == "--self-test":
        from .verify import _self_test
        return _self_test()
    if not args or args[0].startswith("-"):
        raise BadArgs("verify 缺少子命令（metrics/significance/regret/turnover/all）")
    act, rest = args[0], args[1:]
    opts: dict[str, str] = {}
    i = 0
    while i < len(rest):
        k = rest[i]
        if k in ("--run", "--min-profit", "--n-perm", "--n-boot", "--seed", "--annual-days",
                 # 2026-10-22（DEF-20261022-07）：决策等价复现判据的两侧
                 "--run-a", "--run-b"):
            opts[k] = _get(rest, k, i)
            i += 2
        elif k == "--self-test":
            from .verify import _self_test
            return _self_test()
        elif k.startswith("-"):
            raise BadArgs(f"未知参数 {k}")
        else:
            raise BadArgs(f"多余的位置参数 {k!r}")

    def _num(key: str, default):
        v = opts.get(key)
        if v in (None, ""):
            return default
        try:
            return float(v)
        except ValueError:
            raise BadArgs(f"{key} 须为数值，得到 {v!r}") from None

    from . import verify as V
    # ---- repro：**决策等价**判据（DEF-20261022-07）——不读单个 run 的绩效，比两份决策 --------
    if act == "repro":
        a, b = (opts.get("--run-a") or "").strip(), (opts.get("--run-b") or "").strip()
        if not (a and b):
            raise BadArgs("verify repro 需要 --run-a <A> --run-b <B>"
                          "（各给 run 目录或 decisions_final.parquet）")
        try:
            data = V.repro(a, b)
        except FileNotFoundError as e:
            raise BadArgs(str(e)) from None
        _rc = 0 if data["verdict"] == "pass" else 1
        data["kind"] = "repro"
        if as_json:
            _ok(cmd, data, True)
            return _rc                      # 与人读路径同一退出码（否则 CI 里恒绿）
        st, fr, sh = data["structure"], data["frac"], data["sha256"]
        print(f"决策等价复现  A={data['a']}")
        print(f"              B={data['b']}")
        print(f"  行数  A={data['rows']['a']}  B={data['rows']['b']}")
        print(f"  结构多重集  {'✅ 全等' if st['equal'] else '❌ 不等'}"
              f"（only_in_A {st['only_in_a']} / only_in_B {st['only_in_b']}）")
        print(f"  frac round({fr['digits']}) 多重集  {'✅ 全等' if fr['equal'] else '❌ 不等'}"
              f"（原始逐位不同 {fr['raw_diff_rows']} 行，最大绝对差 {fr['max_abs_diff']:.3g}）")
        print(f"  sha256  {'相同' if sh['equal'] else '**不同**（预期：并行 FP 抖动，不作判据）'}")
        print(f"  ⇒ {data['verdict'].upper()}　判据 = {data['criterion']}")
        return _rc

    if not opts.get("--run"):
        raise BadArgs("verify 缺少 --run <run目录>（python -m strategy --help）")
    run = opts["--run"]
    nd = _num("--annual-days", None)
    try:
        if act == "metrics":
            data = V.ext_metrics(run, nd)
        elif act == "significance":
            data = V.significance(run, int(_num("--n-perm", 10000)), int(_num("--n-boot", 10000)),
                                  int(_num("--seed", 42)), nd)
        elif act == "regret":
            data = V.regret(run, _num("--min-profit", 0.01))
        elif act == "turnover":
            data = V.turnover(run, nd)
        elif act == "all":
            data = V.verify_all(run, int(_num("--n-perm", 10000)), int(_num("--n-boot", 10000)),
                                int(_num("--seed", 42)), _num("--min-profit", 0.01), nd)
        else:
            raise BadArgs(f"未知 verify 子命令 {act}（metrics/significance/regret/turnover/all）")
    except BadArgs:
        raise
    except FileNotFoundError as e:
        raise BadArgs(str(e)) from None
    data["kind"] = act
    _ok(cmd, data, as_json)
    return 0


def _run_trace(root_abs: str, rec: dict) -> dict:
    r"""一条 run 的**源文件溯源**（DEF-20261023-01）。

    读该 run 的 `run.json`（p50 1.2 KB，全产物区 3.3k 条合计 ≈4.5 MB ⇒ 逐条读得起；
    **不**读 metrics.json —— 那里 p90 61 KB、最大 2.7 MB，逐条解析会撑内存）。

    旧产物（溯源字段出现之前落的）没有 `strategy_file` ⇒ 该列 `null`（**不追认**），
    只用 `run.json.strategy` 的 basename 推 `strategy_stem`，并按「stem ≠ 产物目录名」
    给出 `strategy_name_mismatch` 启发式（产物目录名 = CONFIG.name，这是落盘规则决定的）。
    """
    rel = os.path.join(str(rec.get("strategy") or ""), str(rec.get("run") or ""))
    run_json = os.path.join(root_abs, rel, "run.json")
    out: dict[str, Any] = {"artifact_dir": os.path.join(root_abs, rel),
                           "strategy_file": None, "strategy_name": None,
                           "strategy_stem": None, "strategy_name_mismatch": None}
    try:
        with open(run_json, encoding="utf-8") as f:
            d = json.load(f)
    except Exception:                    # noqa: BLE001 —— 旧产物/缺文件不阻断检索
        return out
    for k in ("strategy_file", "strategy_name", "strategy_stem",
              "strategy_name_mismatch", "artifact_dir"):
        if d.get(k) is not None:
            out[k] = d[k]
    if out["strategy_stem"] is None and d.get("strategy"):
        _stem = os.path.splitext(os.path.basename(str(d["strategy"])))[0]
        out["strategy_stem"] = _stem
        out["strategy_name_mismatch"] = _stem != str(rec.get("strategy") or "")
    return out


def _runs_scan(args: list[str], cmd: str, as_json: bool) -> int:
    r"""DEF-20261026-15 / DEF-20261022-15：盘点**临时** run 目录（`工作区\回测\runs\`）—— **只读**。

    为什么要它：这些目录是过程中间件（正式产物在 `报告\回测\<策略>\<run>\`），但"哪个能回收"
    过去只能靠人逐个 `ls`：成功与跑崩在目录里长得一样，正式产物在哪要扫 4000+ 个 `run.json`
    才能反推。本命令把三件事一次说清：**状态**（marker / 反向索引）、**体积**、**`inputs\` 残留**。

    证据链（**不猜命名**）：`run.marker.json` 的 `artifact_dir` > `报告\回测\*\*\run.json` 的
    `out_dir` 反向索引 > 无证据（`unknown`，绝不自动回收）。人机双接口：`--json` 出 envelope。
    """
    from . import runs_lifecycle as _rl

    root = _rl.runs_root()
    report_root = None
    i = 0
    while i < len(args):
        k = args[i]
        if k == "--root":
            root = _get(args, "--root", i); i += 2
        elif k == "--report-root":
            report_root = _get(args, "--report-root", i); i += 2
        elif k.startswith("-"):
            raise BadArgs(f"未知参数 {k}")
        else:
            raise BadArgs(f"多余的位置参数 {k!r}")
    if not os.path.isdir(root):
        raise BadArgs(f"runs 目录不存在：{root}")
    sc = _rl.scan(root, report_root=report_root)
    rows = sc.pop("rows")
    sc["top_big"] = [{"name": r["name"], "mb": round(r["bytes"] / 1024 ** 2, 1),
                      "status": r["status"], "artifact": bool(r["artifact_exists"])}
                     for r in sorted(rows, key=lambda r: r["bytes"], reverse=True)[:10]]
    sc["failed_with_inputs"] = [
        {"name": r["name"], "inputs_mb": round(r["inputs_bytes"] / 1024 ** 2, 2),
         "status": r["status"]}
        for r in rows if r["inputs_files"] and r["status"] != "success"][:20]
    _ok(cmd, sc, as_json)
    if not as_json:
        print(f"  runs 根 {sc['root']}（{sc['dirs']} 个目录 / {sc['bytes_mb']} MB）")
        print(f"  状态：success {sc['n_success']} / success-no-report {sc['n_success_no_report']}"
              f" / unknown {sc['n_unknown']}　marker {sc['n_marker']}"
              f"　正式产物存在 {sc['n_artifact_exists']}")
        print(f"  inputs 残留：{sc['n_inputs_retained']} 个目录 / {sc['inputs_bytes_mb']} MB"
              f"（其中非 success {len(sc['failed_with_inputs'])} 个 —— **回收默认不碰**）")
        print(f"  缓存实体（指针指向）：{sc['cached_bytes_mb']} MB"
              f"　反向索引 {'命中缓存' if sc['index_cached'] else '本次重建'}")
    return 0


def _runs_prune(args: list[str], cmd: str, as_json: bool) -> int:
    r"""DEF-20261026-17（P1）+ DEF-20261026-15：`工作区\回测\runs` 里旧 run 的**回收入口**。

    为什么需要：普通回测路径原先从不清理（`sweep`/`stress` 才有 `_clean_inputs`），
    而归档规则又把整个 `回测` 当"在役落点"保护 ⇒ 临时中间件区事实上变成永久区
    （2026-10-26 实测 731 个目录 / 157 GB）。

    四条纪律：
    - **`--plan` 是缺省行为**（不删任何东西，只列候选 + 可回收量）；
    - `--apply` **先移到归档区再删源**（`G:\A-data_archive\回测runs_gc\<日期>\` + `_台账.jsonl`），
      可回滚；
    - 排序键优先 marker 的 `finished_at` → `metrics.json.created_at` → 目录 mtime（不猜内容）；
    - 🔴 **缺省要证据**（`--evidence`，2026-10-27 加）：正式产物目录不存在 ⇒ **不是候选**。
      这一条是 DEF-20261026-15 的验收判据 —— **失败/跑崩 run 仍保留 `inputs\`**（它们是唯一证据）。
      老 run 的"正式产物在哪"由 `报告\回测\*\*\run.json` 的 `out_dir` 反向索引提供（`runs scan` 同源）。
    """
    from . import runs_lifecycle as _rl

    root = _rl.runs_root()
    report_root = None
    older_than = _rl.DEFAULT_OLDER_THAN_DAYS
    keep_last = _rl.DEFAULT_KEEP_LAST
    per_strategy = False
    protect_hours = _rl.DEFAULT_PROTECT_HOURS
    require_artifact = True
    apply_ = False
    i = 0
    while i < len(args):
        k = args[i]
        if k == "--root":
            root = _get(args, "--root", i); i += 2
        elif k == "--report-root":
            report_root = _get(args, "--report-root", i); i += 2
        elif k == "--older-than":
            older_than = float(_get(args, "--older-than", i)); i += 2
        elif k == "--keep-last":
            keep_last = int(_get(args, "--keep-last", i)); i += 2
        elif k == "--protect-hours":
            protect_hours = float(_get(args, "--protect-hours", i)); i += 2
        elif k == "--per-strategy":
            per_strategy = True; i += 1
        elif k == "--evidence":
            require_artifact = True; i += 1
        elif k == "--no-evidence":
            require_artifact = False; i += 1
        elif k == "--apply":
            apply_ = True; i += 1
        elif k == "--plan":
            i += 1
        elif k.startswith("-"):
            raise BadArgs(f"未知参数 {k}")
        else:
            raise BadArgs(f"多余的位置参数 {k!r}")
    if not os.path.isdir(root):
        raise BadArgs(f"runs 目录不存在：{root}")

    idx = _rl.artifact_index(report_root)
    sc = _rl.scan(root, report_root=report_root, index=idx)
    pl_ = _rl.plan(sc["rows"], keep_last=keep_last, older_than_days=older_than,
                   per_strategy=per_strategy, protect_hours=protect_hours,
                   require_artifact=require_artifact)
    reasons: dict[str, int] = {}
    for s in pl_["skipped"]:
        reasons[s["why"]] = reasons.get(s["why"], 0) + 1
    payload = {"root": root, "apply": apply_, "older_than_days": older_than,
               "keep_last": keep_last, "per_strategy": per_strategy,
               "protect_hours": protect_hours, "require_artifact": require_artifact,
               "evidence_source": ("run.marker.json + 报告\\回测 反向索引"
                                   if require_artifact else "无（--no-evidence）"),
               "runs_total": len(sc["rows"]), "candidates": pl_["candidates_n"],
               "reclaim_mb": pl_["reclaim_mb"],
               "candidates_inputs_mb": pl_["candidates_inputs_mb"],
               "skipped_by_reason": reasons,
               "top": [{"name": r["name"], "age_days": r["age_days"], "status": r["status"],
                        "mb": round(r["bytes"] / 1024 ** 2, 1)}
                       for r in pl_["candidates"][:20]]}
    if not apply_:
        _ok(cmd, payload, as_json)
        if not as_json:
            print(f"  （dry-run：未移动任何东西。执行加 --apply）")
            if reasons:
                print("  跳过：" + "　".join(f"{k}={v}" for k, v in sorted(reasons.items())))
        return 0

    arch = os.path.join(_rl.archive_root(), f"回测runs_gc_{datetime.now():%Y%m%d}")
    res = _rl.apply(pl_["candidates"], archive=arch, reason="runs_prune",
                    dry=os.environ.get("ADATA_PRUNE_DRY") == "1")
    payload.update(moved=res["moved"], failed=[f["name"] + ": " + f["error"]
                                               for f in res["failed"]][:10],
                   archive=res["archive"], skipped=list(res["skipped"])[:10],
                   ledger=res.get("ledger"))
    _ok(cmd, payload, as_json)
    return 0 if not res["failed"] else 1


def _mat(args: list[str], cmd: str, as_json: bool) -> int:
    r"""`mat` 命令组：**物化缓存**的人机双接口（DEF-20261026-16；口径正本 `matcache.py`）。

    ```
    mat list                     缓存现状（条目数 / 体积 / 按域按 role 的占用 / 口径版本串）
    mat prune --max-gb N --min-age-days D [--apply]   按 LRU 淘汰（缺省 --plan，不删）
    mat verify --run <run目录>    三态核验：entity / cached / broken（broken ⇒ rc=1）
    mat restore --run <run目录>   把指针指向的实体拷回 `inputs\`（sha 不一致就**不落盘**）
    ```

    为什么 verify 要分三态（本单与 DEF-20261022-15 的共同教训）："没有字段"与"字段说干净"
    必须可区分 —— `cached`（可用）与 `broken`（不可复现）如果都只显示"没实体"，读的人会以为
    一样。`broken` 一律 rc=1，能被调用方与门禁判红。
    """
    from . import matcache as _mc

    sub = args[0] if args else ""
    rest = args[1:]
    if sub == "list":
        i = 0
        while i < len(rest):
            if rest[i].startswith("-"):
                raise BadArgs(f"未知参数 {rest[i]}")
            raise BadArgs(f"多余的位置参数 {rest[i]!r}")
        st = _mc.stats()
        st["entries_detail"] = [
            {"key": d.get("key"), "role": d.get("role"), "domain": d.get("domain"),
             "bytes_mb": round(int(d.get("bytes") or 0) / 1024 ** 2, 2),
             "sha256": str(d.get("sha256") or "")[:16], "uses": d.get("uses"),
             "last_used": d.get("last_used"), "data_epoch": d.get("data_epoch")}
            for d in sorted(_mc.load_entries(), key=lambda d: -int(d.get("bytes") or 0))]
        _ok(cmd, st, as_json)
        if not as_json:
            print(f"  缓存根 {st['root']}（{'启用' if st['enabled'] else '已关闭'}，口径 {st['price_view']}）")
            print(f"  {st['entries']} 条 / {st['bytes_mb']} MB"
                  + (f"　按域 {st['by_domain_mb']}" if st["by_domain_mb"] else "")
                  + (f"　按 role {st['by_role_mb']}" if st["by_role_mb"] else ""))
        return 0
    if sub == "prune":
        max_gb = None
        min_age = None
        apply_ = False
        i = 0
        while i < len(rest):
            k = rest[i]
            if k == "--max-gb":
                max_gb = float(_get(rest, "--max-gb", i)); i += 2
            elif k == "--min-age-days":
                min_age = float(_get(rest, "--min-age-days", i)); i += 2
            elif k == "--apply":
                apply_ = True; i += 1
            elif k == "--plan":
                i += 1
            elif k.startswith("-"):
                raise BadArgs(f"未知参数 {k}")
            else:
                raise BadArgs(f"多余的位置参数 {k!r}")
        if max_gb is None and min_age is None:
            raise BadArgs("mat prune 至少给一条淘汰判据（--max-gb N 或 --min-age-days D）")
        res = _mc.prune(max_gb=max_gb, min_age_days=min_age, apply_=apply_)
        _ok(cmd, res, as_json)
        if not as_json:
            print(f"  候选 {res['candidates']} 条 / {res['reclaim_mb']} MB"
                  f"（现有 {res['entries']} 条 / {res['entries_bytes_mb']} MB）")
            print("  （dry-run：未删任何东西。执行加 --apply）" if not apply_
                  else f"  已删 {res['removed']} 条")
        return 0
    if sub in ("verify", "restore"):
        run = ""
        i = 0
        while i < len(rest):
            k = rest[i]
            if k in ("--run", "--root"):
                v = _get(rest, k, i)
                if k == "--run":
                    run = v
                i += 2
            elif k.startswith("-"):
                raise BadArgs(f"未知参数 {k}")
            else:
                raise BadArgs(f"多余的位置参数 {k!r}")
        if not run:
            raise BadArgs(f"mat {sub} 缺少 --run <run目录>")
        if not os.path.isdir(run):
            raise BadArgs(f"run 目录不存在：{run}")
        if sub == "verify":
            res = _mc.verify_run(run)
            res["ok"] = not res["broken"]
            _ok(cmd, res, as_json)
            if not as_json:
                print(f"  实体 {len(res['entity'])} / 指针可用 {len(res['cached'])}"
                      f" / **不可复现 {len(res['broken'])}**（指针 {res['refs_n']} 个）")
                for b in res["broken"]:
                    print(f"    ✗ {b['basename']}（key {b.get('key')}）：{b.get('why')}")
                if res["broken"]:
                    print("    ⇒ 缓存条目已淘汰：按 spec 重跑同参数即可重建，或"
                          " `mat restore` 前先确认缓存根（本条 rc=1）")
            return 0 if res["ok"] else 1
        res = _mc.restore_run(run)
        _ok(cmd, res, as_json)
        if not as_json:
            print(f"  已拷回 {len(res['restored'])} 件"
                  + (f"　缺失 {len(res['missing'])}" if res["missing"] else "")
                  + (f"　sha 不符 {len(res['sha_mismatch'])}" if res["sha_mismatch"] else "")
                  + (f"　跳过 {len(res['skipped'])}" if res["skipped"] else ""))
        return 0 if not res["sha_mismatch"] else 1
    raise BadArgs("mat 缺少子命令（list | prune | verify | restore）")


def _runs(args: list[str], cmd: str, as_json: bool) -> int:
    """runs 命令组：list（产物区检索；命名与落盘正本见 apps/strategy/reports.py）。

    🔴 DEF-20261023-01（2026-10-23）：每行补**源策略文件**字段（`strategy_file` 绝对路径 /
    `strategy_stem` 文件 stem / `strategy_name` CONFIG 名 / `strategy_name_mismatch`），
    并加 `--file <子串>` 按源文件筛（`--json` 里可直接读）。动机：变体沿用 `CONFIG.name`
    时会与基线**共用同一个产物目录**，只能靠源文件字段分辨"这条 run 是哪个文件跑的"。
    """
    if args and args[0] == "prune":
        return _runs_prune(args[1:], "runs prune", as_json)
    if args and args[0] == "scan":
        return _runs_scan(args[1:], "runs scan", as_json)
    if not args or args[0] != "list":
        raise BadArgs("runs 缺少子命令（list | scan | prune）")
    name, root, want_file = "", "", ""
    i = 1
    while i < len(args):
        k = args[i]
        if k == "--root":
            root = _get(args, "--root", i)
            i += 2
        elif k == "--file":
            want_file = _get(args, "--file", i)
            i += 2
        elif k.startswith("-"):
            raise BadArgs(f"未知参数 {k}")
        else:
            name = k
            i += 1
    from .reports import DEFAULT_ROOT, list_runs
    rows = list_runs(root or None, name or None)
    _root_abs = os.path.abspath(str(root or DEFAULT_ROOT))
    for r in rows:
        r.update(_run_trace(_root_abs, r))
    if want_file:
        _w = want_file.replace("\\", "/").lower()
        rows = [r for r in rows
                if _w in str(r.get("strategy_file") or "").replace("\\", "/").lower()
                or _w in str(r.get("strategy_stem") or "").lower()]
    _ok(cmd, {"root": root or DEFAULT_ROOT, "strategy": name or None,
              "file": want_file or None,
              "count": len(rows), "runs": rows}, as_json)
    return 0


def _loop(args: list[str], cmd: str, as_json: bool) -> int:
    if not args:
        raise BadArgs("loop 缺少子命令（init/status/step/review/journal/resume）")
    act = args[0]
    rest = args[1:]

    # 参数解析（手写，项目惯例）
    work = name = action = note = payload_json = payload_file = ""
    baseline_id = ""
    ttl = 30
    since_seq = 0
    step_name = ""
    pos: list[str] = []
    i = 0
    while i < len(rest):
        k = rest[i]
        if k == "--work":
            work = _get(rest, "--work", i)
            i += 2
        elif k == "--name":
            name = _get(rest, "--name", i)
            i += 2
        elif k == "--baseline-id":
            baseline_id = _get(rest, "--baseline-id", i)
            i += 2
        elif k == "--action":
            action = _get(rest, "--action", i)
            i += 2
        elif k == "--note":
            note = _get(rest, "--note", i)
            i += 2
        elif k == "--payload":
            payload_json = _get(rest, "--payload", i)
            i += 2
        elif k == "--payload-file":
            payload_file = _get(rest, "--payload-file", i)
            i += 2
        elif k == "--ttl":
            ttl = int(_get(rest, "--ttl", i))
            i += 2
        elif k == "--since-seq":
            since_seq = int(_get(rest, "--since-seq", i))
            i += 2
        elif k.startswith("-"):
            raise BadArgs(f"未知参数 {k}")
        else:
            pos.append(k)
            i += 1

    if not work:
        raise BadArgs("缺少 --work <目录>")

    def payload() -> dict[str, Any]:
        if payload_file:
            with open(payload_file, encoding="utf-8") as f:
                return json.load(f)
        if payload_json:
            try:
                return json.loads(payload_json)
            except json.JSONDecodeError as e:
                raise BadArgs(f"--payload 不是合法 JSON: {e}") from e
        return {}

    if act == "init":
        loop = Loop.init(work, name, {"id": baseline_id or "buy_and_hold", "kind": "买入持有"})
        _ok(cmd, {"name": loop.state.name, "work": str(loop.work),
                  "baseline": loop.state.baseline}, as_json)
        return 0

    loop = Loop.load(work)

    if act == "status":
        _ok(cmd, loop.resume_info(), as_json)
        return 0
    if act == "resume":
        info = loop.resume_info()
        _ok(cmd, info, as_json)
        return 0
    if act == "journal":
        entries = loop.journal(since_seq)
        _ok(cmd, {"since_seq": since_seq, "seq": loop.state.seq, "entries": entries}, as_json)
        return 0
    if act == "review":
        if not action:
            raise BadArgs("缺少 --action confirm|rewrite|reject")
        rv = loop.respond(action, note=note)
        _ok(cmd, {"id": rv.id, "point": rv.point, "status": rv.status,
                  "action": (rv.response or {}).get("action"), "note": note}, as_json)
        return 0
    if act == "step":
        if not pos:
            raise BadArgs(f"step 缺少步名（顺序：{' → '.join(STEPS)}）")
        step_name = pos[0]
        pl = payload()
        # —— backtest 步自动管线（payload 带 strategy+bars 时）——
        out = loop.step(step_name, pl, ttl_minutes=ttl)
        _ok(cmd, out, as_json)
        return 0

    if act == "iterate":
        # 2026-09-29 补缺：loop.iterate() 一直存在但 CLI 未接（round3 实战踩到）
        out = loop.iterate()
        _ok(cmd, out, as_json)
        return 0

    raise BadArgs(f"未知 loop 子命令 {act}")


if __name__ == "__main__":
    sys.exit(main())
