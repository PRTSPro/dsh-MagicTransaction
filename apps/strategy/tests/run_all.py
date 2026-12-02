# -*- coding: utf-8 -*-
r"""策略层测试总入口（2026-10-01 新增，全项目 review 发现）。

**问题**：`run_tests.py`（技能与文档里被当作"策略层测试=26 例"的入口）只跑自身定义的用例，
**完全不覆盖** `test_manage.py` / `test_universe.py` / `test_loop.py` / `test_reports.py` ——
实测这四个文件另有 119 例（31+51+15+22），其中 `test_manage.py` 长期存在 1 个 FAIL
（拒单剪枝时间键与 merge 判据分裂 → pruned 静默为 0）无人知晓。

**用法**：`python tests\run_all.py [--only manage,universe] [--full]`
退出码：0 全过 / 1 有失败（可直接作门禁）。

## 2026-10-21 审查 D3/D8（本文件的判据改造）

- **D3①：SKIP 不再隐身**。修复前汇总列只抓含「结果/合计」的那一行、且**只看 rc**：
  `[SKIP] …` 天然不含这两个词 ⇒ 整条判据"没执行"与"通过"在总表里长得一样
  （`test_etf_source.py` 更彻底 —— 连汇总行都没有，总表显示「（无汇总行）」）。
  现约定：**每个套件必须打一行** `结果：PASS=… FAIL=… SKIP=…`；本文件解析三个数、
  总表出 `PASS/FAIL/SKIP/判读` 四列，`SKIP>0` 一律 WARN（**rc 不变** —— 是否让 SKIP
  改 rc 属口径变更，须老板表态）；**缺汇总行判红**（那是"这行数字没人能核"）。
- **D8：固定名测试产物被纳入清理**。修复前清理只删"本次运行新增 + 前缀属于四族"的
  目录 ⇒ `_tmp_etf_src` / `_xcheck_out` 这类**固定名**产物双重逃逸（前缀不匹配、
  且第二次跑时已在 `_before` 里）⇒ 实测留了 11 天；而固定名还会让"门禁跑 + 手工跑"
  互相覆盖。现口径两条腿：
  ① 套件改用 `tempfile.mkdtemp(prefix="_adata_…")`（唯一名，天然进清理白名单）；
  ② 本文件**跑前**清掉已退役的固定名遗留（`_RETIRED_FIXED_DIRS`），跑后清本次新增。
  🔴 只清 `apps\strategy\tests\` 下、且名前缀/名字在表里的目录 —— 别把别处的
  `_state\tmp` 之类当垃圾（`路径.py::tempdir()` 的落点由调用方自己 rmtree）。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# 🔴 **stdout/stderr 强制 UTF-8**（2026-10-02 交付评估）：本文件汇总行打印 `✓`/`✗`，
# 而 Windows 管道/重定向下 Python 默认 stdout 是 **GBK** ⇒ `UnicodeEncodeError`
# （实测 rc=1 + traceback，而各套件其实全绿）⇒ 门禁的"策略层测试"域**假红**。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

HERE = os.path.dirname(os.path.abspath(__file__))


def _safe_tmp_root() -> str:
    """给**子套件**钉临时根：一律 `<仓根>\\_state\\tmp`（2026-10-22）。

    两个实测理由（缺一条都不行）：
    ① 本机受限会话下 `%TEMP%` 不可写 ⇒ CPython `tempfile` 候选表最后一项是 **cwd**
       （stdlib 原话 "As a last resort, the current directory."）⇒ 套件 `mkdtemp()` 把
       临时目录建进仓根（实测 `mg_scale_*` 7 个 / `tmp*` 6 个，2026-10-20~22）；
    ② 更要紧的：**本机由本进程拉起的子进程（Rust `strategy.exe`）在 `%TEMP%` 下建子目录会被
       拒**（实测 `RuntimeError: 回测失败 error: 创建状态目录失败
       C:\\Users\\…\\Temp\\tmpXXXX\\manage_state: 拒绝访问 (os error 5)`）——
       即父进程能写 %TEMP%、子进程不能 ⇒ 只探"父进程可写"是不够的。
       实测对照：TMP 指 `_state\\tmp` 后 `test_manage` **52/52 PASS**。
    所以这里**无条件**钉到仓内兜底区（不在扫描面、不进备份），不做"系统临时盘可用就放行"的条件分支。
    """
    root = Path(HERE).resolve().parents[2]          # HERE=…\apps\strategy\tests ⇒ parents[2]=E:\A-data
    d = root / "_state" / "tmp"
    try:
        d.mkdir(parents=True, exist_ok=True)
        (d / f".w_probe_{os.getpid()}").write_bytes(b"x")
        (d / f".w_probe_{os.getpid()}").unlink()
        return str(d)
    except OSError:
        import tempfile as _tf

        return _tf.gettempdir()


_TMP_ENV = {k: _safe_tmp_root() for k in ("TMP", "TEMP", "TMPDIR")}
#: 本进程也钉（`tempfile` 一旦把 cwd 缓存进 `tempdir` 就改不回来了）
import tempfile as _tf_mod  # noqa: E402

_tf_mod.tempdir = _TMP_ENV["TMP"]


#: 套件往 tests/ 里漏的临时目录前缀（2026-10-20 实测四族；见 main() 里的清理段）
_TMP_PREFIXES = ("_adata_", "mg_scale_", "strat_snap_", "tmp")
#: 已退役的**固定名**测试产物（D8，2026-10-21）：套件已改用 `_adata_*` 唯一名，
#: 这两个名字不会再被写 ⇒ 跑前无条件清掉（它们是测试自己的垃圾，不是用户数据）。
_RETIRED_FIXED_DIRS = ("_tmp_etf_src", "_xcheck_out")
PY = sys.executable

#: 套件汇总行契约（D3）：`结果：PASS=n FAIL=n SKIP=n`。
#: 另兼容历史格式 `合计：n 通过 / n 失败`（无 SKIP 段 ⇒ 记 0）。
_RE_SUMMARY = re.compile(r"结果：PASS=(\d+)\s*FAIL=(\d+)(?:\s*SKIP=(\d+))?")
_RE_SUMMARY_OLD = re.compile(r"合计：(\d+)\s*通过\s*/\s*(\d+)\s*失败")

# (键, 文件名, 说明)
# 🔴 `文件名` 可以是**一个字符串**，也可以是**多个文件的元组**（B1 · 2026-11-10）：
#    多文件 = 同一套件的多个钉子，聚合口径见 main() 里的循环（rc 取任一非 0、计数求和、
#    每个文件都必须打汇总行）。为什么需要：新增判据若另起一个套件键，`--only <老键>`
#    就**跑不到它** —— 本仓栽过四次的「判据没人跑」正是这个形态。
SUITES = [
    ("core", "run_tests.py", "阶段 2 验收：防前视/性能/契约"),
    ("manage", "test_manage.py", "manage 契约与两遍管线"),
    ("universe", "test_universe.py", "universe 解析/池/逐日成分"),
    ("loop", "test_loop.py", "研发循环状态机"),
    ("reports", "test_reports.py", "回测产物 9 件套/复现"),
    ("crypto", ("test_crypto.py", "test_crypto_cost_provenance.py",
                "test_crypto_meta_provenance.py",
                "test_crypto_funding_required.py",
                "test_crypto_caliber_golden.py"),
     "加密域：源判定/universe/装配口径/市场路由/两域守卫"
     " + **成本/资金费来源回显**（B1：EngineDefault/Config/Flag 三态 + 零回归 + 撒谎必拒）"
     " + **交易所真值入仓**（B6：meta_source 三态 + tiers_env + 新鲜度判据能变红）"
     " + **资金费 fail-closed**（B4a：未声明 ⇒ BadArgs 给三条路；"
     "B4c：fixed 路径自动读 period_h + 产物 period_source 出声 + `--funding-interval-h 8` 复现旧口径）"
     " + **共享口径单一来源**（B8：crypto_caliber ↔ 金标 476 例逐例 + 真 run 2207 笔逐字段对拍）"),
    # 2026-10-16 缺陷单 DEF-20261016-06：crypto: 清单的字符集 [A-Z0-9]{2,20} 比库内真实符号集窄
    # （symbol_meta 528 行里 5 个非 ASCII 符号）⇒ 一个符号就让整串（253 只）失配。本套件钉住
    # 「逐符号点名」：含负对照（旧文案必须判红）+ 真变异证明（关掉修复 ⇒ 17 例 FAIL）。
    ("crypto_symbol_state", "test_universe_crypto_symbols.py",
     "crypto: 清单逐符号点名（DEF-20261016-06）"),
    # 2026-10-23：引擎改口径（`weight`=目标名义/权益 + `--weight-rebalance` + `--notional-lev`）
    # 与「试跑轮（capital=1e9）撞逐符号档位末档 ⇒ rc=3」的修复 —— 策略侧口径与试跑剥离的钉子。
    ("crypto_sizing", "test_crypto_sizing_weight.py",
     "加密仓位/杠杆口径（Σweight≤1 · frac 旧口径可复现 · 试跑剥离 --maint-tiers）"),
    # 2026-11-30（DEF-20261130-09，Javes 在 R5E 重跑时撞上）：试跑轮剥 `--maint-tiers`
    # 却不改 `--cost-provenance` 的自述 ⇒ 引擎一致性校验判「说 Flag 却没旗标」⇒
    # **显式档位表 + converge>0（缺省 4）的加密回测全废 rc=2**。本套件钉「剥旗标与自述一起改」，
    # 且回退修复必红（本地镜像规则 + 端到端各一条）。
    # 2026-11-30（DEF-20261117-05，老板批「A全按推荐」第①③步）：库里 5 只中文标的没有 D-MMR 覆盖 ⇒
    # 进池就把整轮打崩（rc=3 零产物）；本套件钉「显式跳过 + 记账」与「排除表白名单 fail-closed」。
    ("crypto_nonascii", "test_crypto_nonascii_symbols.py",
     "非 ASCII 标的：装配处显式跳过+记账（不改 D-MMR）+ exclude_symbols 白名单（拼错仍拒）"),
    ("trial_strip", "test_trial_flag_strip.py",
     "试跑轮剥旗标必须连 --cost-provenance 自述一起改（DEF-20261130-09；修前 rc=2）"),
    # 2026-10-13 期货域接线轮：把当轮手工验过的三件事转成**永久钉子** ——
    # 市场路由（年化 244 而非加密的 365）、`trading_day` 必须 8 位 YYYYMMDD、
    # 真实合约的 `in_universe` 覆盖守卫（`fut_main` 只有单日快照 ⇒ 覆盖不到就静默全错）。
    ("fut", "test_fut.py", "期货域：源判定/universe/域目录/装配口径/三道守卫/引擎路由"),
    ("crypto_xcheck", "test_crypto_xcheck.py",
     "加密收益路径跨实现对拍（returns_oracle ↔ 引擎；无成本口径）"),
    ("crypto_manage", "test_crypto_manage.py",
     "加密 manage(ctx) 两遍路径（managed_crypto：列契约/方向语义/target 反手/端到端）"),
    # 2026-11-30（DEF-20261110-72）：ctx.target_weight 两侧口径分裂的钉子 ——
    # A 股 [0,1] ⇒ qty（整手取整）、加密 [-1,1] ⇒ weight（小数），
    # 两者在「目标名义额 ÷ 权益」层等价；docstring 取值域/落地字段 + 越界负对照都要能变红。
    ("ctx_target_weight_parity", "test_ctx_target_weight_parity.py",
     "target_weight 两域口径对照（A股 qty vs 加密 weight；docstring + 能变红的越界/字段断言）"),
    # 2026-10-03 全项目 review §8「结构性」第 11 条：A 股 engine.rs ↔ returns_oracle 的
    # 跨实现差分从**一次性脚本**（工作区\回测复权口径_20260929\_oracle_duel.py）转正。
    # 加密域靠同一形态的网抓出 4 个真 bug，而 A 股此前只有自证式单测。
    ("ashare_xcheck", "test_ashare_xcheck.py",
     "A 股跨实现差分（撮合引擎 ↔ 收益率路径 oracle；单标的买入持有，逐点 1e-9）"),
    # 2026-10-07：把「跑一次回测」从"写脚本"变成"一条 CLI 命令"的那一轮 —— 门面/端到端/自建 ind 快照。
    ("backtest", "test_backtest_cli.py",
     "回测 CLI（参数校验/退出码/envelope/人读）+ 端到端九件套 + manage 自建 ind 快照逐位一致"),
    # 2026-10-21（lead 交付）：P3 段间编排（account_loop）+ 模拟盘（paper）的**权益曲线**回归
    # —— 审查 X1 的钉子：权益必须从**段初账户**起算（修前每段都从 capital 重放 ⇒ 合并曲线
    # = 最后一段）、横轴不得含未来日期、跨日累计而非每天重建。夹具自建、不连库（秒级）。
    ("account_loop", "test_account_loop.py",
     "P3 段间编排 + 模拟盘：权益曲线从段初账户起算 / 横轴无未来日期 / 累计口径（审查 X1）"),
    # 2026-11-30（DEF-20261110-73）：模拟盘 `cursor.json` 的**提交点** —— 修前是"边跑边写、
    # 非原子"，中途抛错/被杀就指向没做完的那天 ⇒ 重跑跳过该日。本套件注入异常、验证
    # 「游标不动 + 重跑日子集合不变 + 不自洽游标回退重做」。
    ("paper_cursor", "test_paper_cursor.py",
     "模拟盘 cursor 提交点：原子写 + 产物校验 + 中断重跑不跳日（DEF-20261110-73）"),
    # 2026-10-10：ETF 域接入策略层（bars="etf" + etf_ind.sql + etf_rotation 策略）——
    # 源判定 / 双视图列契约 / raw x adj_factor 自洽 / ind 快照列齐（含沪深300 MA30 闸门列）。
    ("etf_source", "test_etf_source.py",
     "ETF 数据源（bars=etf：列契约/口径自洽/ind 快照/gate_ok）"),
    # 2026-10-10（B1）：策略层 fin_sql 与因子系统 zoo DSL 的**口径对拍** ——
    # 同一因子两套实现必须排序等价；数值差异（zscore）显式验等式，防止跨系统串口径。
    ("etf_factor_parity", "test_etf_factor_parity.py",
     "B1 口径对拍：策略层 fin_sql ↔ zoo DSL（排序等价 + zscore 等式）"),
    # 2026-10-11：移植 CHESHI（D:CHESHI）bt/ 工具箱的后处理验证集 verify ——
    # 指标口径（Sortino/Calmar/Sterling/盈亏比）/ FIFO 逐笔配对 / 显著性（含退化零分布守门）/
    # 换手容量；含与引擎 perf 的真实 run 对账（总收益、最大回撤逐位一致）。
    ("verify", "test_verify.py",
     "后处理验证集（verify：指标/配对/显著性/换手 + CLI 契约 + 真实 run 对账）"),
    # 2026-10-12：参数寻优（sweep）—— 网格→平坦区稳健推荐→OOS 只验证。
    # 编排用**打桩管线**（不跑真回测），平坦区含「负指标恒为单点」的原版 bug 回归。
    # 2026-10-12：A 股成本开关（此前费率写死 ⇒ 成本敏感性只能事后摊派估算）。
    # 钉「不传=逐位不变」/ 单变量可算 / 零成本 ≡ 无摩擦 oracle / 异域 fail-closed。
    ("ashare_costs", "test_ashare_costs.py",
     "A 股成本开关（佣金/印花/滑点覆盖 + 零成本对拍 + 异域拒跑）"),
    # 2026-10-12：成本压力测试（真引擎重放；与 verify 的"只读不重跑"两条纪律）。
    ("stress", "test_stress.py",
     "成本压力测试（run 元数据/场景表/编排/判读/产物/CLI 契约）"),
    ("sweep", "test_sweep.py",
     "参数寻优（spec 校验/网格/平坦区符号回归/类别与布尔/编排/OOS 只验证/CLI 契约）"),
    # 🔴 2026-10-22（缺陷单 DEF-20261022-08）：`test_artifact_contract.py` 是 2026-10-21 审查
    # B2/B3/B7/B8 的产物契约套件，但**一直没登记进 SUITES** ⇒ 那 22 例从来没在门禁里跑过
    # （本仓栽过四次的「判据没人跑」同款）。本轮把输入并发写检测（`inputs_dirty`）也放进该套件，
    # 顺手把它接上触发点：现在删掉 `_inputs_block`/报告告警 都会让门禁红。
    ("artifact_contract", "test_artifact_contract.py",
     "产物契约（B2/B3/B7/B8 + **输入并发写 inputs_dirty**：块形状/verified 三态/只新增键/报告告警）"),
    # 2026-10-15：D7 DuckDB 溢写堆积（上一会话实测一次回测在 apps\.tmp 堆 47.5GB）。
    # 判据：策略执行连接必须显式设 temp_directory/memory_limit/threads（与 sources.py 六处同口径）、
    # 溢写必须落在**指定目录**（真的触发一次溢写再看）、仓库内 apps\.tmp 新增 = 0。
    ("spill", "test_d7_spill.py",
     "D7 溢写（策略连接资源三项 + 溢写落点 + apps\\\\.tmp 零新增 + fail-closed 负例）"),
    # 2026-10-17 缺陷单 DEF-20261017-04：加密频率的**声明层**一致性 —— `crypto:4h`（Binance
    # 原生周期）此前四处白名单一处都不含，生产侧 4h 频率切换被挡在装配之前。本套件把四处
    # 声明（sources.CRYPTO_FREQS / CRYPTO_SPAN_MINUTES / loader.VALID_FREQS /
    # pipeline.CRYPTO_WANT_FREQ）与源侧常量 `_cryptosrc.BINANCE_INTERVALS/INTERVAL_MS`
    # 绑成一条链：删任意一处的 4h 项 ⇒ 立刻红（四例变异自证见工作区留痕）。不连库。
    ("crypto_freqs", "test_crypto_freq_whitelist.py",
     "加密频率声明层一致性（四处白名单互一致 + 源侧常量链 + 4h 正例/负例 + 六条既有周期冻结）"),
    # 2026-10-18 task-3「域分派收成一张表」阶段 1：`sources.DOMAINS` 注册表的一致性判据。
    # 判据不是"表写对了没"，是 **查表结果 ≡ 既有 if/elif 分派链**（本文件把那条链逐行复刻成
    # 参照实现 `_legacy_domain`，两者在 30 例真值表上必须给同一个域）+ 声明层同源
    # （market/allow_short/annual_days/day_offset_s 对齐既有正本、reject_code_key 文本钉 Rust
    # emits、manage_ref 真 import 真取函数）+ 四个域的**真实示例策略**生效 bars 落到期望域。
    # **本套件只加表不改分派**：它绿 = 阶段 1 的"查表 == 分支"成立（阶段 2/3 才能动 pipeline/live）。
    # 不连库、不跑回测（秒级）。
    ("domains", "test_domains_registry.py",
     "资产域注册表一致性（查表≡既有分派链 30 例 + 声明层同源 + 四域真实策略生效 bars）"),
    # 2026-10-18 task-3 阶段 2/3 的**收敛判据**：四个分派文件（pipeline/reports/live.feeds/
    # live.report）里 `is_*_spec` 直调 / `market == "<域>"` 字面比较与赋值 / spec 前缀判域
    # **全部计数为 0**（域知识只许出现在 `sources.DOMAINS`）。AST 扫描（非文本 grep：注释/docstring
    # 里的名字不算）。阶段 1 时它是 30 处待收敛（红），阶段 2 收敛到 5 处，阶段 3 归零 ⇒ 本套件
    # 绿 = 单一来源达成。写权外的同类分派（`apps/strategy/cli.py:793` 的 `startswith(("crypto","fut"))`）
    # **只报不判红**（本轮写权不含 cli.py），列在输出里以免藏盲区。
    ("dispatch", "check_dispatch_single_source.py",
     "域分派单一来源（四文件 0 直调/0 市场字面/0 spec 前缀；AST 扫描）"),
    # 2026-11-11（DEF-20261110-36）：`strategy snapshot` 退役收口 —— 它 2026-09-28 就"退役"了，
    # 但只补了一条 stderr 警告 ⇒ 照跑照产**前复权**基础层（与双视图口径不同），没有任何一层报错。
    # 本套件钉四件：模块已移入 `_retired/` 且无残留导入；两个作用域的 `--help` 都标「已退役+替代入口」；
    # 不带 `--i-know` ⇒ **rc=2 且不产文件**；带 `--i-know` ⇒ 明确 degraded（不是静默产出）。
    # 可证伪性：同一文件跑主仓（未修）⇒ 判据 1/3 必红（红证留痕见缺陷单）。
    ("snapshot_retired", "test_snapshot_retired.py",
     "snapshot 退役收口（模块搬家/两处 --help 标注/缺省 rc=2 不产文件/--i-know 显式 degraded）"),
    # ================= 2026-10-21 深度审查「策略层测试有效性」两条新增（test-efficacy）========
    # 结构与行为两层分开两个文件：`test_engine_behaviors.py` 直喂引擎（撮合/会计层），
    # `test_layers.py` 走管线（跨层透传面 + 收敛）。
    # 盲区②③④：T+1 可卖不足（真账户 46/61 条拒单的唯一原因，此前只有 docstring）、
    # `defer_max` 顺延超限（此前只有参数回显断言）、除权除息**引擎会计层**（此前只有
    # test_verify.py:206-238 的后处理 verify 层，xcheck 明写"区间内无除权时等价"）。
    # 夹具全是 4~8 根合成日线，不连库、秒级；含**反向变异**（关掉 --xdxr ⇒ 权益腰斩）自证能变红。
    ("engine_behaviors", "test_engine_behaviors.py",
     "引擎行为断言：T+1 拒单 / defer_max 顺延超限 / 除权除息会计层（qty×2·成本÷2·权益连续）"),
    # 盲区①⑤：跨层透传面（`weight` 目标权重 / `risk` 风控配置 / `step` 多腿）—— 前科 MINE-01
    # 「缺省参数没透传差 +31.86pp」，同一 bug 类在 weight 上零覆盖；以及两遍 manage
    # 「打满 converge 上限仍未收敛」这条路径（此前 converged 断言**全部为 True**，0 处 False，
    # 且 test_manage.py:320 的注释与 :329 的断言相反）。
    ("layers", "test_layers.py",
     "跨层透传面（weight/risk/step ⇒ 产物列 ≡ 引擎实收列）+ 两遍 manage 达上限未收敛"),
    # ================= 2026-10-22 缺陷单 DEF-20261022-01 / -04 的两条钉子（dev-crypto-data）=====
    # 两条都是「装配层**静默**错」的形状：数据看着正常、判据全绿、结果不可用。
    # 夹具自建（临时候 DuckLake + 合成 bars），**不连真库**、秒级；真库那两批假行已被清，
    # 用真库测只会**恒绿**（假绿）—— 所以这里刻意不依赖真库。
    ("crypto_zero_vol", "test_crypto_sources_zero_vol.py",
     "加密 bars 零量持平 bar 闸门（DEF-20261022-01：1d 剔除 + meta 记数；负对照：1m 一根不删）"),
    ("crypto_warmup", "test_crypto_sources_warmup.py",
     "加密 bars 预热前伸（DEF-20261022-04：声明解析 fail-closed / 365 日参考窗有值 / age_bars 不变）"
     " + D5（DEF-20261022-17：策略 SQL 长窗 > 前伸 ⇒ meta 点名短窗估计）"),
    # ================= 2026-10-27 缺陷单 DEF-20261024-08：加密规则型滚动成员（PIT 池）=====
    # 判据分三层：① 模块 hermetic 自检（合成库手算对拍 / 指纹 / PIT 截断不变性 / 负例必被抓）；
    # ② 本文件自己的独立夹具（`members_at` 假设集 ≠ **当日成员** —— 实测有人拿前者当后者
    #    比对决策，3 个日期里 1 个漏判、1 个多判 2 只）；③ **管线接线**文本钉（守卫 A 静态 +
    #    守卫 B 决策后，且**单遍/两遍两条路径都要守** —— 本轮实测踩到只加两遍路径 ⇒
    #    单遍策略跑出 8 条非成员开仓仍 rc=0）。核心部分不连库、秒级。
    ("crypto_roll", "test_crypto_pool.py",
     "加密滚动成员 PIT 池（DEF-20261024-08：手算对拍 / 指纹冻结 / PIT 截断 / 负例被抓 / "
     "members_at≠当日成员 / 守卫 A+B 双路径接线）"),
    # ================= 2026-10-22 缺陷清理轮（defects-dev）的两条钉子 ====================
    # D1/D2（DEF-20261022-11/-12）：两遍管线的**锚点 fail-closed** —— 目标权重型 manage 在
    # 幻想锚点（capital=1e9）下算错仓位、状态反馈型 manage 在 prev 下结构上不收敛，两条都曾
    # 以 rc=0 交付"看起来正常"的读数。判据带四处负对照（prev 不拒跑 / 只用 close() 的 manage
    # 不拒跑 / 纯信号策略不拒跑 / 静态粗筛不认同名参数），避免把合法策略一起毙掉。
    ("anchor_failclosed", "test_manage_anchor_failclosed.py",
     "两遍管线锚点 fail-closed（D2 幻想权益拒绝跑 / D1 未收敛+状态反馈原语拒绝跑 / 三处负对照）"),
    # D4（DEF-20261022-14）：策略在受限命名空间执行 ⇒ import 报错必须指路；外加 D5 的静态
    # 底座（sql_window_need_bars 的 docstring/FOLLOWING 两条负对照）。不连库、秒级。
    ("restricted_ns", "test_loader_restricted_ns.py",
     "受限命名空间 import 报错指路（D4）+ 原语静态粗筛与 SQL 长窗扫描的负对照（D5 底座）"),
    # DEF-20261022-22：预热前伸撞资金费覆盖守卫（新上市标的头缺 28h）⇒ **标的排除机制**。
    # 判据带三处负对照（不声明不删任何标的 / 拼错不误伤标的集 / 清空拒跑），全用临时 DuckLake。
    ("crypto_exclude", "test_crypto_exclude.py",
     "加密标的排除（DEF-20261022-22：符号规则与 universe 同源 / 三档优先级 / meta 留痕 / 三处负对照）"),
    # DEF-20261022-18：目标权重**日频再平衡**（opt-in）—— 端到端开/关两组对照 +
    # 减仓成交 + 零拒单 + 死区。判据能变红：引擎退回"Δ≤0 拒单" ⇒ 两组逐字相同。
    ("weight_rebalance", "test_weight_rebalance.py",
     "目标权重双向（DEF-20261022-18：开/关成交笔数必须不同 / 减仓生效不被买回 / 零拒单 / 死区）"),
    # DEF-20261023-03（主体）：**账本口径的目标组合重设** `--target-portfolio` 的 Python 接线。
    # 病灶：引擎能力有了，但 `run_backtest_pipeline` 不把 `CONFIG.params.target_portfolio`
    # 翻成引擎旗标 ⇒ 策略文件**够不到**那个能力（只有手搓 strategy.exe 能用）。
    # 判据 = 缺省不带键（引擎回显 enabled=False / 无 wgt:rebalance 行 / 只有建仓一笔）
    #      + CONFIG 声明后真传进引擎（enabled=True / 目标下调真减仓 / 末态名义额贴新目标）
    #      + 域守卫纯函数（ashare/fut 开 ⇒ BadArgs）+ **负例自证**（monkeypatch 摘掉旗标 ⇒ 判据红）。
    ("target_portfolio", "test_target_portfolio_wiring.py",
     "目标组合重设接线（DEF-20261023-03：缺省不加旗标 / CONFIG 声明即生效 / 域守卫 / 负例自证）"),
    # ================= 2026-10-26 缺陷清理轮（strategy-py）：期货 manage 原语记账 ==========
    # DEF-20261026-09：`FutManageResult` 原**没有** `primitives` 字段 ⇒ `pipeline` 的 D1/D2
    # 两条 fail-closed 对期货是**死代码**（`getattr(mgr,"primitives",())` 恒空）、产物
    # `manage.primitives_used` 恒 `[]`（假阴性：看着像"这条 run 很干净"）。
    # 判据：单元（ctx.target/equity_now 记账、close/open 不记）+ 端到端（trial 锚点 + ctx.target
    # ⇒ BadArgs；prev 不拒跑且产物看得见原语）+ 三处负对照。变异自证见
    # `工作区\缺陷单清理_20261026\strategy-py\_mutate_fut_primitives.py`（去掉记账 ⇒ 端到端不再拒跑）。
    ("fut_primitives", "test_fut_manage_primitives.py",
     "期货 manage 原语记账（DEF-20261026-09：D1/D2 对期货不再是死代码 / 产物 primitives_used 非空）"),
    # DEF-20261026-10：两种返回路径的 **interface 对等**。修前是两个手写 `res` 字典
    # （单遍 18 键 / 两遍 19 键，共同键靠人肉同步）⇒ `corporate_actions` 只在单遍侧，
    # 所有 manage 型 run 静默缺这一段且无判据会红。现 = 一个 `_build_result` + `extra`。
    # 判据：结构层（两遍 ⊇ 单遍 + 两边都有 corporate_actions）+ 端到端（同域两 run 键集）
    # + **负例自证**（测试内 monkeypatch 让两遍路径丢键 ⇒ ⊇ 断言必须变红）。
    ("result_parity", "test_result_interface_parity.py",
     "返回 interface 对等（DEF-20261026-10：两遍键集 ⊇ 单遍 + corporate_actions 两侧都在 + 负例自证）"),
    # DEF-20261026-13 A（本轮只做"可观测"那一项）：manage 段偏慢/事件轴过大 ⇒ stderr 一行
    # WARN + 产物 `manage.slow_warn`（**rc 不动、决策与绩效逐位不变**）。缓存那部分已拆到
    # DEF-20261026-16（本单不再写缓存口径）。
    # 判据：两条触发腿（events>20000 / seconds>60）+ 负对照（正常量级一句都不许有）
    # + **阈值常量冻结 20000/60.0**（提阈值 = 放宽口径 = 红线）+ 端到端两次跑逐位一致。
    ("manage_slow_warn", "test_manage_slow_warn.py",
     "manage 慢告警（DEF-20261026-13A：events/seconds 两条触发腿 + 负对照 + 阈值冻结 + 不改读数）"),
    # ================= 2026-10-26 缺陷单 DEF-20261026-17：run 目录生命周期 ==============
    # 病灶：普通回测路径从不清理中间件（只有 sweep/stress 有 _clean_inputs），单 run 的
    # `inputs/` 占 99%（A股日线 2 月 89.9 MB / 加密 1m 4.66 GB），731 个 run 积到 157 GB。
    # 修法：成功 run 落盘后删**可重建**的 bars/ind/entries（decisions/manage_state 永不动），
    # `--keep-inputs` 显式保留；另给 `strategy runs prune`（缺省 dry-run、--apply 先移归档区）。
    ("run_inputs_pruned", "test_run_inputs_pruned.py",
     "run 目录生命周期（DEF-20261026-17：删大件/留证据、keep-inputs 逃生口、prune dry-run 不动盘）"),
    # ================= 2026-10-27 缺陷清零轮 · 产物生命周期 / 物化缓存 ====================
    # DEF-20261026-15 + DEF-20261022-15（run 目录生命周期）：marker 状态标记、`报告\回测` 反向索引、
    # 回收计划（缺省要证据 ⇒ **失败 run 的 inputs 永不进候选**）、`runs scan` / `runs prune`、
    # `metrics/run.json` 的 `run_id`+`report_dir`（一步定位正式产物）。
    # 判据全部带对照：`--no-evidence` 才放行的对照组、`auto_gc` plan vs apply 的目录数对比
    # （N 从 20 → 30 目录数恒 = keep_last ⇒ **不随 N 线性增长**）、TOCTOU 复核。
    ("runs_lifecycle", "test_runs_lifecycle.py",
     "run 目录生命周期（DEF-20261026-15/-22-15：marker/反向索引/证据回收/auto_gc/报告字段）"),
    # DEF-20261026-16（物化缓存）：`_cache/mat` 内容寻址 + run 目录只留 `*.ref.json` 指针。
    # 判据 = 指纹 miss 的 12 条单项负例（池/区间/窗口/频率/universe_mode/预热/fin_sql/口径/水位/域/role）
    # + 同参数 5 次只 1 份 + run 目录 ≤5MB + 撞 key 不同字节 ⇒ 不复用（sha_mismatch）
    # + 水位 fail-closed + `ADATA_MAT_CACHE` 三档（缺省 off = 旧行为 / pointer / link）
    # + verify/restore 自愈 + LRU 淘汰 + funding 不进可缓存集合（边界等式）
    # + **边界等式**（缓存接管集合 == pruner 清理集合，funding 绝不被接管）。
    ("matcache", "test_matcache.py",
     "物化缓存（DEF-20261026-16：指纹 miss 12 项 / 5 次 1 份 / sha 兜底 / 水位 fail-closed / 回滚）"),
    # ================= 2026-10-25 缺陷单 DEF-20261025-02：bars 内存阀的覆盖口 ==============
    # 病灶：`input.rs` 的 `BAR_ROWS_LIMIT = 15_000_000` 是**写死常量**，`main.rs` 的 intraday
    # 又另写一份 ⇒ 加密 1m 全窗（40 只 × 990 天 = 57,024,000 行）只能 rejected。
    # 修法 = **显式 opt-in** 的 `ADATA_BAR_ROWS_LIMIT`：缺省逐位不变、非法值 fail-closed、
    # 生效可见（stderr + `data.bars_rows`）。判据全部**带对照运行**：同一 1200 行夹具
    # 「缺省放行 vs 设 1000 被拒」⇒ 任何"两处都写死常量"的退化实现都必红（已用改造前的
    # 二进制实测 36 FAIL 自证）；另含 intraday 阀同源、九种非法值、缺省留痕块。
    ("bars_rows_limit", "test_bars_rows_limit.py",
     "bars 内存阀覆盖口（DEF-20261025-02：缺省 15M 不变 / env 可调 / 非法值 fail-closed / 留痕）"),
    # ================= 2026-10-27 缺陷清理轮（strat-fix）的两条新判据 =====================
    # DEF-20261026-20 的 **Python 半边**：引擎侧白名单（2026-10-26）看不见"在写入侧就被丢掉"
    # 的列（`0.15 AS stop_loss` 根本进不了 decisions 文件）⇒ 这里钉写入侧：差集报警、
    # stderr 点名、产物 `extra_cols`、契约白名单与 `scripts\v2\策略契约\契约校验.py` 漂移检测，
    # 外加**存量 4,209 份 decisions 零误伤**抽样（`ADATA_DECISION_COLS_FULL=1` 跑全量）。
    # DEF-20261026-14 判据③：`bars_intraday` 的收盘确认位移必须读**域表**（`day_offset_s`），
    # 不许硬编码 15h —— crypto 是 7×24 无收盘（域表写 23:59:59），硬编码会让它前视 ≤8h59m。
    # 判据：缺省/A股/ETF/期货/未注册 ⇒ 54000s（逐位不变）；crypto ⇒ 86399s 且**必须与 A 股不同**。
    ("close_confirm_offset", "test_close_confirm_offset.py",
     "bars_intraday 收盘确认位移读域表（DEF-20261026-14：crypto 23:59:59 / 其余 15h 不变）"),
    ("decision_cols", "test_decision_cols.py",
     "decisions 列契约写入侧（DEF-20261026-20：被丢弃列必须出声 / 契约漂移 / 存量零误伤）"),
    # DEF-20261022-19 推荐 A：`--converge-tol`（缺省 0 = 逐位不变）。判据 = 容差语义
    # （tol=0 时 1e-7 的差也算不收敛 / 方向与空值变化永远不收敛）+ CLI 值域 fail-closed
    # + 产物留痕（缺省不多键）+ **负对照**（缺省 vs 显式 0 的 decisions_final sha256 相同）。
    ("converge_tol", "test_converge_tol.py",
     "收敛容差 --converge-tol（DEF-20261022-19A：缺省 0 逐位不变 / 正负例 / 留痕）"),
    # ================= 2026-10-27（strategy-py）两张单的钉子 ======================
    # DEF-20261023-04 ②：单轮 manage 模式（`--manage-once` / `--params manage_once`）。
    # 病灶：两遍管线在"纯减仓 manage（止损/止盈）"上照样跑满 converge（OOS 实测 4 轮），
    # 而后面几轮买的是**对这类 manage 无意义**的收敛证据。判据 = 准入 fail-closed（状态反馈型
    # 原语在单轮模式下拿不到收敛证据 ⇒ rc=2，比两遍版更严）+ 源码级钉子（先拒后花钱 / 单轮分支
    # 里不许出现 1e9 幻想本金 / 终跑轮不带 --trial / 产物键只在启用时写）+ 端到端（真库、2 标的）
    # 单轮 vs 两遍的产物差异（`manage.mode/anchor/converge_skipped` 只单轮有）。
    ("manage_once", "test_manage_once.py",
     "单轮 manage 模式（DEF-20261023-04②：准入 fail-closed / 真实本金锚点 / 产物留痕 / 端到端）"),
    # DEF-20261025-06：判域探针**吞掉策略自身的 BadArgs** ⇒ 数据源退化成 lake（域=ashare）
    # ⇒ 下游报「--taker-rate 只对加密域生效」把排查方向带偏（现场是 universe 里混了 `牛来USDT`）。
    # 判据 = 负对照（旧写法必须吞成 'lake' 且文案确实说「域=ashare」）+ 探针上抛 + 旗标文案
    # 按 `market` 分叉 + **真 CLI 端到端**（rc=2 点名非法标的、不出现「域=ashare」）+ 回退钉子。
    ("domain_probe_gate", "test_domain_probe_gate.py",
     "判域探针与加密旗标守卫（DEF-20261025-06：BadArgs 不许吞 / 文案指向真因 / 端到端点名）"),
    # ================= 2026-10-31（回测交付读数轮）：老板「我要回测，你就跑回测，给我结果」====
    # 事故面：一次真实交付走了 42 步 / 8.9 分钟，回测本身 29.4 秒；其中 8 步是**手写脚本算基准
    # 与 alpha**（AGENTS.md 的合格线必须给 beta 中性化 alpha，而系统此前没有该口径的实现）。
    # ① verdict：合成数据构造 `r_s = α + β·r_b`（β=2 / α 每日常数）⇒ beta 与年化 alpha **逐位可解**；
    #    三条合格线（夏普 1.00 / MDD 20.41% / alpha 12.57%）**各有刚好不过的反例**必须判不合格
    #    （判据被放松 ⇒ 本套件变红）；缺件 / 缺 window_perf ⇒ BadArgs 点名（不许半截读数）。
    # ② cli_help：**帮助即接口** —— 解析器接受的旗标必须全在 `USAGE`（= `--help` 唯一来源）。
    #    事故真相：`_backtest` 接受 44 个旗标而 help 漏 20 个（含 `--taker-rate/--slippage`），
    #    Agent 据此判定"加密成本开关不存在" ⇒ 空转 13 步去读源码找路。
    ("verdict", "test_verdict.py",
     "回测交付读数 verdict（beta/alpha 逐位可解 + 三条合格线反例 + 缺件 fail-closed）"),
    ("cli_help", "test_cli_help_coverage.py",
     "帮助即接口（解析器旗标 ⊆ --help / 高价值旗标可发现 / 每个子命令有用法块）"),
    # DEF-20261027-11：布林腿 4h 桶投影前视（`s.time = g.t4_end` 在"截断在桶中间"时把不完整桶
    # 当桶末 ⇒ 截断版提前出信号）。判据 = 截断 vs 全量 布林腿不一致=0 + 就地抹掉判据必须变红 + 完整数据逐行一致；~35~100s（真库 5m，bars 不完整则打印理由 SKIP）。
    ("boll_trunc_pit", "test_boll_trunc_pit.py",
     "布林腿 4h 桶投影 PIT（DEF-20261027-11：截断 vs 全量 布林腿不一致=0 + 负例自证 + 回测读数不变）"),
    # ================= 2026-11-01 缺陷单 DEF-20261028-10：回测可复现性 ==================
    # 病灶：`bars` 快照归档即被 prune（matcache 缺省 off）⇒ 事后**无法**对账"同一窗口复算
    # 是否还是同一份数据"；单里 307 行信号不一致因此只能靠猜。
    # 修法：`apps\strategy\recheck.py` —— 用**同一装配入口**重物化 → 比 `bars_sha256`
    # （+ 可选 `--replay` 比 `decisions_final.signal` 逐位），判别树把"数据变了"与
    # "代码变了"一刀切开。判据（能变红）：篡改 run.json 的 `bars_sha256` ⇒ 必须 rc=1；
    # 正常 run ⇒ rc=0；端到端另钉**装配确定性**（同参重物化两次必须逐字节同）。
    ("recheck", "test_recheck.py",
     "回测复算核验（DEF-20261028-10：篡改 sha⇒rc=1 / 正常⇒rc=0 / 装配确定性 / 判别树 7 分支）"),
    # ================= 2026-11-03（REQ-20261103-02）：组合生成器头注释 ↔ LEGS 同源 =========
    # 病灶：`compose.py` 模板硬编码「缺省组合 = sh + lb + panic（…ub 不进组合）」，而 LEGS
    # 2026-11-01 轮4 起**含 ub** ⇒ 生成文件头注释与真实组成相反，差点据此把正确 run 判废。
    # 判据三组：头注释由 LEGS 渲染（写死名单=红）/ 改 note 不改 SQL / 在册 `crypto_magic_r4b.py`
    # 与 LEGS+元数据**逐字节同源**（= `compose.py --check` 进测试 —— 此前没有任何门禁在跑它）。
    ("compose", "test_compose.py",
     "组合生成器头注释 ↔ LEGS 同源（REQ-20261103-02：名单/条数/备忘自动同步 + 生成物逐字节同源）"),
    # ================= 2026-11-03（DEF-20261103-19）：sh 腿「声明与行为不符」 ==============
    # 病灶：`crypto_bear_rally_fade_4h` 的声明出场（tp/sl/hold_bars）只在**单段 span 内**成立；
    # 同一标的连续触发时新 span 抬高止损线 + `cover` 取并集 ⇒ signal 恒 −1、出场被吞
    # （TIAUSDT 2025-07：11 次触发 / 77 根 / 段内 21 根已越止损线仍未出场）。
    # 判据 = 「登记判据」`observed_holds == DECLARED_SEMANTICS_HOLDS`：现在 False==False 判绿；
    # **行为被改成"一仓一 span"⇒ observed 变 True ⇒ 判红**（点名翻转登记 + 同步文档）。
    # 另含负对照（单次触发段 40 根 0 越线 = 声明成立）+ D2b 文档一致（腿头注释 + NOTES.md）。
    ("sh_consecutive", "test_bear_rally_fade_consecutive.py",
     "sh 腿连续触发吞没出场（DEF-20261103-19：77 根 > hold_bars 40 / 21 根越止损线 / 登记判据 / 负对照 / D2b）"),
    # ================= 2026-11-03（REQ-20261103-10）：sh 腿「400 日龄」门槛的窗口依赖 ========
    # 病灶：门槛 `rn >= 2400` 数的是 `row_number()` = **本轮装载窗口内**行号，而组合只前伸 800 根
    # 4h ⇒ 门槛实际 = 「起跑点 + 1600 根 = +266.7 天」。全窗恰好有 800 根前伸 ⇒ 正常；
    # 2026 子窗（起点 2026-01-01）门槛 2026-09-24 才放行，而当年事件都在 2026-07 前 ⇒ **整窗 0 信号**
    # ⇒ 生产模式拿子窗做的稳健性验证整张表作废。修法 = 组合文件钉绝对起算点 `bars_start`。
    # 判据（能变红）：子窗的 sh 信号行必须与全窗同段**逐位相同**（未修 ⇒ 0 vs 40 判红）
    # + 两次物化的 `effective_start` 必须相等 + 夹具自证（合成序列真造出了触发，防"两边都 0"假绿）。
    # 用临时 DuckLake + 合成 4h 序列，不连真库、秒级。
    ("sh_age_gate", "test_sh_age_gate_window.py",
     "sh 腿 400 日龄门槛的窗口无关性（REQ-20261103-10：子窗≡全窗同段 / 装载起点一致 / 夹具自证）"),
    # ================= 2026-11-04：上一条判据的**覆盖面缺口**（r5 漏 bars_start 的根因）=======
    # 病灶：`sh_age_gate` 的 `GEN = crypto_magic_r4b.py` —— **只钉一个文件** ⇒ `crypto_magic_r5.py`
    # 缺 `bars_start` 时被三道关全放过（那个测试 7/7 PASS / 门禁 / 注册验收），而 2026 子窗里
    # sh 腿 **signal=-1 = 0 行 / 0 天**（补上后 720 行 / 64 天），sh 占约 40% 净额 ⇒ 子窗整条腿不存在。
    # 本套件把判据升级成**扫全部 `crypto_magic_*.py`**：凡 SQL 含「装载窗口内行号年龄门槛」
    # （`row_number() OVER (PARTITION BY <sym> ORDER BY time) AS a` 且 `a >= <整数>`）⇒ 必须声明
    # `CONFIG["bars_start"]`（8 位日期、不晚于 period[0]）。唯一例外 = **腿 sha 已过期**的历史留档
    # （compose 已无法复现）⇒ 列 SKIP 并点名（豁免不外溢：过期不成立即判红）。
    # 判据能变红：真在役文件的「删掉 bars_start」副本 ⇒ FAIL（临时目录里跑同一套扫描，不改本体）。
    ("magic_bars_start", "test_magic_bars_start.py",
     "组合策略全员必须声明 bars_start（r5 漏项根因：扫全部 crypto_magic_* / 门槛检测 / 留档例外可验 / 端到端变红）"),
    # ================= 2026-11-05（REQ-20261105-02）：交易复盘的 R4「期望根数/桶对齐」=========
    # 病灶：`trade_review._expected_bars` 用 `round(Δ/4h)+1`（强平）⇒ 强平成交时刻**不在 4h 栅格上**
    # 时多算一根（实测 r5 基准 run：LUNA2/TRB/TIA/DYDX 四笔 Δ=3.75/6/115.75/15h，期望 2/3/30/5 根 /
    # 实得 1/2/29/4 根）⇒ R4 假红 ⇒ **fail-closed 一个字节都不落盘**，标准回合层（roundtrips.parquet /
    # review.json）在这条 run 上根本生成不出来，复盘只能自写脚本绕过。另一处：1m 精算窗末 `close_time+4h`
    # 会扫过平仓后的行情（TIAUSDT `--precise all` MAE 虚增 2.83pp、极值时刻落在平仓之后）。
    # 判据：① 4 笔真强平 + 网格性质 + 银行家舍入反例；② 1m 窗 == 4h 窗逐桶相同；
    # ③ 旧公式负对照（回滚 ⇒ 必红）；④ **合成库**正常绿 / **真缺一根必须红**（fail-closed 不许放宽）/
    # 旧公式必须红；⑤ r5 真 run 端到端（缺件 SKIP）；⑥ 栅格平仓新旧逐位相同（只可能动非栅格强平）。
    ("trade_review_bucket", "test_trade_review_bucket.py",
     "交易复盘 R4 期望根数/4h 桶对齐（REQ-20261105-02：非栅格强平不再假红 / 真缺 bar 仍红 / 1m窗≡4h窗）"),
    # ================= 2026-12-01（DEF-20261116-05）：交易复盘的决策协议 =================
    # 病灶：`trade_review.attach_legs` 写死 `frac` 列 ⇒ weight 协议 run（decisions_final 无 frac）
    # 在 SQL 绑定阶段就 BinderException（rc=3），三件产物一件都产不出。第二处：路径层把 4h 写死在
    # 桶函数与 `freq='4h'` 里 ⇒ 1h 策略（本单样本 cmo_extreme_1h）修好协议后仍被 R4/R5 判红
    # （实测 bars_missing=8 / R5 violations=6）。另：大 run 的查询会把 DuckDB 进度条写进 stdout，
    # 污染 `--json`（实测 6,481 字节前缀）。
    # 判据：① frac 协议读数不变；② weight 协议不崩且 weight 原样进回合（不换算）；③ frac 列在但全空
    # ⇒ 按 weight 判（不许静默 0 命中）；④ 两列都无/全空 ⇒ rc=2 可读；⑤ 旧 SQL 负对照必抛；
    # ⑥ bar 频率跟 run 产物走（4h 缺省 ⇒ 既有读数逐位不变）；⑦ 真 run 端到端（缺产物 SKIP 不假绿）。
    ("review_protocol", "test_review_protocol.py",
     "交易复盘决策协议自适应（DEF-20261116-05：weight 协议不再 rc=3 / 两列都无 ⇒ rc=2 / 1h run 不再 R4 假红）"),
    # ================= 2026-11-05（REQ-20261105-24）：已移除的定仓键 =====================
    # 病灶：2026-11-02 `812d6ed` 从引擎删掉 `notional_lev` 并让 Python 侧 fail-closed，
    # 但仓里 4 个加密策略文件仍写着它 ⇒ **潜伏 3 天、一次都跑不起来**（`[bad_args]`）。
    # 三个判据口子：① `策略死参数.py` 的 ENGINE_READ 白名单里登记着它（判据替不存在的引擎能力背锅）；
    # ② 门禁「策略契约」四段都不看 CONFIG.params 的键；③ tests 里没有扫 examples 的静态用例。
    # 本套件 = 那条缺失的静态扫面（examples 全员 + 反证 / 负对照 / 守卫仍在 / 白名单不再撒谎）。
    ("removed_params", "test_removed_params.py",
     "已移除定仓键（REQ-20261105-24：examples 扫面 / 反证能红 / 合法键负对照 / 守卫与白名单仍一致）"),
    # ================= 2026-11-22：策略库布局 + 正式版声明（老板当日令）=================
    # 病灶：39 个策略平铺在 `examples\crypto\`，谁正式谁研究只写在 README（且缺 15 行）⇒
    # 部署/监控/准入各自解析路径，2026-11-17 因"复制父文件漏 live 块"出过事故。
    # 本套件钉 `layout.py` 这条单一真相：位置⇔身份 / 重名 fail-closed / 声明与 CONFIG.params
    # 一一对应（含默认值与 sha 绑定）/ SQL 裸数字只列不判；另含真实策略库的形态点数。
    ("layout", "test_layout.py",
     "策略库布局 + 正式版声明（位置⇔身份 / find fail-closed / 声明↔CONFIG.params / sha 绑定 / SQL 裸数字）"),
]


def _summary_of(out: str) -> tuple[int, int, int] | None:
    """从套件输出里取最后一个汇总行 → (PASS, FAIL, SKIP)；取不到返回 None（D3）。"""
    tail = [ln.strip() for ln in out.splitlines() if ln.strip()]
    for ln in reversed(tail):
        m = _RE_SUMMARY.search(ln)
        if m:
            return int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
        m = _RE_SUMMARY_OLD.search(ln)
        if m:
            return int(m.group(1)), int(m.group(2)), 0
    return None


#: 产物区**允许清单**：跑完出现这些**不算污染**（Python 字节码 / 缓存）。
#: 判断口径 = 文件级快照差集 - 允许清单；旧实现用"目录集合差"⇒ 既有目录里多出文件看不见。
_ALLOW_ARTIFACTS = ("__pycache__/", ".pytest_cache/")
#: 快照时整体跳过的目录（体积大且与产物无关；它们自身由允许清单兜底）。
_SNAP_SKIP_DIRS = {"__pycache__", ".pytest_cache"}


def _snapshot_files(base: Path) -> dict[str, int]:
    """产物区**文件级**全量快照 → `{相对 posix 路径: 字节数}`（无界扫描禁止，只走一层层 os.walk）。"""
    out: dict[str, int] = {}
    base = Path(base)
    for dp, dns, fns in os.walk(base):
        dns[:] = sorted(d for d in dns if d not in _SNAP_SKIP_DIRS)
        for fn in fns:
            p = Path(dp) / fn
            rel = p.relative_to(base).as_posix()
            try:
                out[rel] = p.stat().st_size
            except OSError:
                out[rel] = -1
    return out


def _classify_files(before: dict, after: dict,
                    allow: tuple[str, ...] = _ALLOW_ARTIFACTS) -> dict:
    """纯函数：跑前后**文件集** → 分类。不碰磁盘（自检与主流程共用同一实现）。

    · `pollution`   **跑前目录已存在**却多出的文件（+ tests\\ 根下的新增文件）⇒ 真污染 ⇒ 判红
                    （旧实现只比"目录集合"，这类完全看不见）
    · `removed`     跑前有、跑后没了 ⇒ 有人删产物 ⇒ WARN
    · `allowed`     命中允许清单 ⇒ 只登记，不判
    """
    def _allowed(rel: str) -> bool:
        return any(rel.startswith(a) or rel == a.rstrip("/") for a in allow)

    before_dirs = {r.split("/", 1)[0] for r in before if "/" in r}
    pollution: list[str] = []
    allowed: list[str] = []
    for rel in sorted(set(after) - set(before)):
        if _allowed(rel):
            allowed.append(rel)
        elif "/" not in rel:
            pollution.append(rel)           # tests\ 根下新增文件（无目录归属）
        elif rel.split("/", 1)[0] in before_dirs:
            pollution.append(rel)
        # 其余 = 新目录里的文件：由主流程按"目录是不是本次临时前缀"分类（泄漏/并发）
    removed = sorted(set(before) - set(after))
    return {"pollution": pollution, "allowed": allowed, "removed": removed}


def _p4_self_test() -> list[str]:
    """P4 的**内置负例**（`main()` 开头无条件跑）：判据自己坏了就不许继续跑套件。

    负例钉的是"代理量"本身：①既有目录内多出文件（旧口径看不见）必须判污染；
    ②新目录里的文件不许算污染（并发回测新增目录不得误红）；③删除必须可见。
    """
    fails: list[str] = []
    with tempfile.TemporaryDirectory(prefix="p4_self_") as td:
        base = Path(td)
        (base / "_adata_a").mkdir()
        (base / "_adata_a" / "keep.txt").write_text("1", encoding="utf-8")
        b = _snapshot_files(base)
        # ① 既有目录内新增文件 ⇒ 必须污染（旧"目录集合差"口径下恒绿）
        (base / "_adata_a" / "leak.txt").write_text("2", encoding="utf-8")
        r1 = _classify_files(b, _snapshot_files(base))
        if r1["pollution"] != ["_adata_a/leak.txt"]:
            fails.append(f"① 既有目录内新增文件没判污染：{r1}")
        # ② 新目录里的文件 ⇒ **不算污染**（按目录分类，避免并发误红）
        (base / "concurrent_x").mkdir()
        (base / "concurrent_x" / "out.txt").write_text("3", encoding="utf-8")
        r2 = _classify_files(b, _snapshot_files(base))
        if r2["pollution"] != ["_adata_a/leak.txt"]:
            fails.append(f"② 新目录里的文件被误判成污染：{r2}")
        # ③ 删除可见（WARN 用）
        (base / "_adata_a" / "keep.txt").unlink()
        r3 = _classify_files(b, _snapshot_files(base))
        if "_adata_a/keep.txt" not in r3["removed"]:
            fails.append(f"③ 删除没被发现：{r3}")
        # ④ 允许清单命中 ⇒ 不判污染
        (base / "__pycache__").mkdir()
        (base / "__pycache__" / "x.pyc").write_text("x", encoding="utf-8")
        r4 = _classify_files(b, _snapshot_files(base))
        if "__pycache__/x.pyc" in r4["pollution"]:
            fails.append(f"④ 允许清单失效：{r4}")
    return fails


def main() -> int:
    _st = _p4_self_test()
    if _st:
        print("✗ 产物区判据自检失败（判据自身坏了，先修判据；这不是套件失败）:")
        for _x in _st:
            print("  - " + _x)
        return 3

    argv = sys.argv[1:]
    only = None
    if "--only" in argv:
        i = argv.index("--only")
        only = {s.strip() for s in (argv[i + 1] if i + 1 < len(argv) else "").split(",") if s.strip()}
    extra = [a for a in argv if a == "--full"]

    picked = [s for s in SUITES if only is None or s[0] in only]
    if not picked:
        print(f"--only 未匹配任何套件；可选：{', '.join(s[0] for s in SUITES)}")
        return 2

    def _topdirs() -> set[str]:
        try:
            return {p.name for p in Path(HERE).iterdir() if p.is_dir()}
        except OSError:
            return set()

    # 🔴 2026-10-20（门禁体系评估轮实测）：**套件会往 tests/ 里漏临时目录，只增不减**。
    # 实测：`_adata_axcheck_*` / `_adata_costs_*` / `mg_scale_*` / `tmp*` 四族，
    # 每跑一遍门禁（= 本文件一次）就新增 ~13 个，跑前 19 个 → 跑后 32 个（合计 4.1MB）。
    # 根因：那些套件用 `tempfile.mkdtemp(dir=HERE)` 建夹具后**不删**（改用 `TemporaryDirectory`
    # 要逐个改 13 处套件代码，风险大）。这里在**父进程**做"跑前后快照对比"：
    # **只删本次运行新增的、且前缀属于测试专用的目录** ⇒ 不碰任何既有/用户数据。
    #
    # 🔴 2026-11-12（`DEF-20261112-14` P4）：旧口径 = **目录集合差** —— 两个方向都错：
    #    ① 既有目录里**多出文件**（真污染）完全看不见；② 别人并发跑回测新增的目录
    #    被算成"本次新增" ⇒ **误删/误红**。现改为**文件级全量快照 + 允许清单**：
    #    既有目录内新增文件 ⇒ 判红；新增目录里的文件 ⇒ 只按目录分类（临时前缀=泄漏，其余=并发 WARN）。
    _before = _snapshot_files(Path(HERE))
    _before_dirs = _topdirs()

    # D8 跑前清理（2026-10-21）：**已退役的固定名**产物 —— 它们永远不会出现在
    # `_tmpdirs() - _before` 里（前缀不匹配 + 第二次跑时已存在）⇒ 修复前实测留了 11 天。
    # 只清本表点名的两个名字（且只在 tests\ 下），别的一概不动：`_state\tmp`、
    # `工作区\*` 之类属于别的套件/岗位自己 rmtree 的范围。
    _retired = []
    for _name in _RETIRED_FIXED_DIRS:
        _p = Path(HERE) / _name
        if _p.is_dir():
            try:
                _sz = sum(f.stat().st_size for f in _p.rglob("*") if f.is_file())
            except OSError:
                _sz = 0
            shutil.rmtree(_p, ignore_errors=True)
            _retired.append((_name, _sz))
    if _retired:
        print("（D8 跑前清理：已删退役的固定名测试产物 "
              + "，".join(f"{n} / {s / 1e6:.1f}MB" for n, s in _retired) + "）")

    rows, failed = [], []
    t_all = time.time()
    for key, fn, desc in picked:
        # 🔴 一个套件可以是**多个文件**（B1 · 2026-11-10）：`test_crypto_cost_provenance.py`
        #    挂在 `crypto` 套件里，而不是另起一个键 —— 否则判据 `--only crypto` 跑不到它，
        #    而"新测试没人跑"正是本仓栽过四次的同款（见文件头 D3 段）。
        #    聚合口径：套件 rc = 任一文件非 0 即非 0；PASS/FAIL/SKIP 逐文件求和；
        #    **每个文件都必须打汇总行**（任一文件缺 ⇒ 整个套件按「无汇总行」判红）。
        fns = (fn,) if isinstance(fn, str) else tuple(fn)
        t0 = time.time()
        outs: list[str] = []
        rcs: list[int] = []
        sums = []
        for _fn in fns:
            path = os.path.join(HERE, _fn)
            r = subprocess.run([PY, path] + extra, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", cwd=HERE,
                               # 子套件也钉 UTF-8：它们同样打印 `✓`/`⚠`（同上，防 GBK 假红）
                               # + 临时根（2026-10-22）：套件的 mkdtemp 不许落仓根
                               env={**os.environ, "PYTHONIOENCODING": "utf-8", **_TMP_ENV})
            _out = (r.stdout or "") + (r.stderr or "")
            rcs.append(r.returncode)
            outs.append(_out if len(fns) == 1 else f"### {_fn}\n{_out}")
            sums.append(_summary_of(_out))
        el = time.time() - t0
        out = "\n".join(outs)
        sm = None if any(s is None for s in sums) else (
            sum(s[0] for s in sums), sum(s[1] for s in sums), sum(s[2] for s in sums))
        rc = next((c for c in rcs if c != 0), 0)
        fn_label = "+".join(fns)
        rows.append({"key": key, "fn": fn_label, "rc": rc, "el": el,
                     "sum": sm, "out": out})
        if rc != 0:
            failed.append((key, fn_label, out, f"rc={rc}（逐文件 rc={rcs}）"))
        elif sm is None:
            # D3：rc=0 但**没有汇总行** ⇒ 这套件到底跑了几条判据没人能核（修复前
            # `test_etf_source.py` 就是这样，总表只能显示「（无汇总行）」）。
            failed.append((key, fn_label, out,
                           "rc=0 但没有汇总行（每套件必须打一行 "
                           "`结果：PASS=… FAIL=… SKIP=…`）"))
        elif sm[1] != 0:
            failed.append((key, fn_label, out, f"汇总行 FAIL={sm[1]} 但 rc=0（自相矛盾）"))

    # 跑后：文件级快照 diff + 目录分类（P4，2026-11-12）
    # 清掉测试临时目录（D8，2026-10-21 扩口径）：
    # ① `_adata_*` = **唯一名**家族（mkdtemp）⇒ 只可能是测试产物、永不复用 ⇒ **全删**（含
    #    上一次"单跑套件"留下的孤儿 —— 修复前它们只能等下一次 run_all，实测会留一整天）；
    # ② 其余三族（`mg_scale_` / `strat_snap_` / `tmp`）仍**只删本次新增**：名字可能与人手工
    #    调试目录重名，宁可保守（"不碰既有数据"的口径不变）。
    # ③ **新增但前缀不属测试族的目录 = 别人并发跑回测的产物 ⇒ 只 WARN，绝不删**（旧口径会误删）。
    _after_dirs = _topdirs()
    _new_dirs = _after_dirs - _before_dirs
    _leaked_names = sorted(d for d in _new_dirs if d.startswith(_TMP_PREFIXES)) + \
        sorted(d for d in _after_dirs if d.startswith("_adata_") and d not in _new_dirs)
    _concurrent = sorted(d for d in _new_dirs if d not in set(_leaked_names))
    _cls = _classify_files(_before, _snapshot_files(Path(HERE)))
    _freed = 0
    for _name in dict.fromkeys(_leaked_names):
        _p = Path(HERE) / _name
        if not _p.is_dir():
            continue
        try:
            _sz = sum(f.stat().st_size for f in _p.rglob("*") if f.is_file())
        except OSError:
            _sz = 0
        shutil.rmtree(_p, ignore_errors=True)
        _freed += _sz
    if _leaked_names:
        _uniq = list(dict.fromkeys(_leaked_names))
        print(f"（已清理测试临时目录 {len(_uniq)} 个 / {_freed / 1e6:.1f}MB"
              f"：{', '.join(_uniq[:4])}{' …' if len(_uniq) > 4 else ''}）")
    if _cls["pollution"]:
        # 🔴 判红：既有目录里多出文件 = 真污染（旧"目录集合差"口径下恒绿，这是本单 P4 的病灶）
        print(f"✗ 产物区污染 {len(_cls['pollution'])} 个文件（既有目录内新增，非允许清单）：")
        for _rel in _cls["pollution"][:10]:
            print(f"    + {_rel}")
        if len(_cls["pollution"]) > 10:
            print(f"    … 其余 {len(_cls['pollution']) - 10} 个")
        failed.append(("产物区", "(跑前后快照)", "\n".join(_cls["pollution"]),
                       f"既有目录内新增 {len(_cls['pollution'])} 个文件"))
    if _concurrent:
        print(f"⚠ 新增目录 {len(_concurrent)} 个不属测试前缀 ⇒ 视为并发产物，**未删未判红**："
              f"{', '.join(_concurrent[:4])}{' …' if len(_concurrent) > 4 else ''}")
    if _cls["removed"]:
        print(f"⚠ 产物区跑后有 {len(_cls['removed'])} 个文件消失（有人删/改了产物区？）："
              f"{', '.join(_cls['removed'][:3])}{' …' if len(_cls['removed']) > 3 else ''}")

    # ---------------- 总表（D3：SKIP 上桌） ----------------
    print("=" * 96)
    print(f"{'套件':<20} {'退出码':<6} {'耗时':<8} {'PASS':>5} {'FAIL':>5} {'SKIP':>5}  判读")
    print("-" * 96)
    n_skip_suite, skip_total = 0, 0
    for row in rows:
        sm = row["sum"]
        p, f, s = sm if sm else (0, 0, 0)
        if sm is None:
            verdict = "✗ 无汇总行"
        elif row["rc"] != 0 or f:
            verdict = "✗ 失败"
        elif s:
            verdict = f"⚠ SKIP {s}（判据未执行）"
        else:
            verdict = "✓"
        if s:
            n_skip_suite += 1
            skip_total += s
        print(f"{row['key']:<20} {'✓' if row['rc'] == 0 else '✗'} {row['rc']:<4} "
              f"{row['el']:>6.1f}s {p:>5} {f:>5} {s:>5}  {verdict}")
    print("-" * 96)
    print(f"合计 {len(rows)} 套件 / {time.time() - t_all:.1f}s"
          + (f"　⚠ {n_skip_suite} 套件共 {skip_total} 处 SKIP（= 判据未执行，不等于通过）"
             if skip_total else ""))
    print("=" * 96)

    if failed:
        print(f"\n失败套件 {len(failed)} 个 —— 下面是各自的输出尾部：")
        for key, fn, out, why in failed:
            print(f"\n--- {key} ({fn}) —— {why} ---")
            print("\n".join(out.splitlines()[-25:]))
        return 1
    if skip_total:
        # 口径（不变）：SKIP 只告警，不改 rc —— 是否让 SKIP 判红属口径变更，须老板表态。
        print(f"全部套件通过 ✓（但有 {skip_total} 处 SKIP：见上表「判读」列；"
              f"门禁不传 --full 时 core 套件的全市场性能判据即在此列）")
        return 0
    print("全部套件通过 ✓")
    return 0


if __name__ == "__main__":
    sys.exit(main())
