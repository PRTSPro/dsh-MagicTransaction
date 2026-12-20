# -*- coding: utf-8 -*-
r"""判据自检（汇总）：把「判据脚本自带的自检」真正跑起来，一个域收口（2026-10-22 新增）。

## 为什么需要（这是本仓复发 4 次的那一类）

已知陷阱「`--self-test` 只跑自检、不跑全量判据 ⇒ 把它加进门禁那条命令会"用自检顶掉真判据"」
与「模块写了、没人调用 = 孤儿」是同一族：**判据脚本里写了 `--self-test`，但门禁跑它时从不带这个旗标**
⇒ 那几条自检**从来没在门禁里执行过**，于是可以长期漂移成恒 FAIL 而无人知
（史实：`原始层质检` 的自检漂成恒 FAIL、`加密归档源` 写了 82 条自检却没人调用）。

2026-10-22 建本域时实测：**10 个判据脚本**属于这一类（`--self-test` 的调用点在 `if a.self_test:` 里，
而 GATES 的命令行不带该旗标）：

    ┌ 业务层重建 ─ 元数据一致性 ─ 原始层开关一致性 ─ 原始层接入 ─ 必驻层体检
    └ 期货质检 ─ 未定义名检查 ─ 池库体检 ─ 仓根洁净度 ─ 文本完整性

它们的域说明里**都写着"含 N 例自证"**，而实际上门禁一次都没跑过 —— 说明文字与事实不符。

## 做法（为什么是"一个汇总域"而不是"10 个新域"）

真正的修法是给每个域加 `--self-test` 旗标，但那会让**该域只跑自检、不跑真判据**；
分列 10 个「（自检）」域则会把这套约定膨胀成 20 条。所以这里用一个**薄分发器**：
把每个目标当作子进程跑 `--self-test`，逐个报 rc 与耗时，任一非 0 ⇒ 本域 FAIL。

    R1 任一目标 rc != 0 ⇒ FAIL（点名：目标 / rc / 输出末行）
    R2 目标超时 ⇒ FAIL（`--timeout` 缺省 300s/目标；超时不等于通过）
    R3 目标脚本不存在 ⇒ FAIL（**不许静默跳过** —— 删了脚本却留登记 = 判据消失）

## 加新目标

在 `TARGETS` 里加一行 `(名字, [参数...])`；`自检覆盖.py` 会把"有 `--self-test` 却没人跑"的脚本判红，
两边是互锁的（**这就是它不会腐烂的原因**）。

## 用法

    %PY% scripts\v2\质检\判据自检.py [--json] [--only 名字1,名字2] [--timeout 300] [--jobs 4]

退出码：0 全过 · 1 有红 · 2 bad_args
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                              # noqa: BLE001
        pass

COMMAND = "判据自检"
#: `ADATA_ROOT` 优先、字面量兜底 —— 与 `scripts\v2\路径.py:51-56`、`共享层边界.py`、
#: `挂载硬编码收敛.py` 同款约定。为什么必须支持：门禁本身要在**工作树**里能跑
#: （2026-11-11 实测：写死 `E:\A-data` 时在 worktree 跑本器，全部目标都报「脚本不存在」，
#:  新登记的判据当场验不了）。
ROOT = Path(os.environ.get("ADATA_ROOT") or r"E:\A-data")
QC = ROOT / "scripts" / "v2" / "质检"
PY = sys.executable or str(ROOT / ".venv" / "Scripts" / "python.exe")

#: 并发度缺省值（2026-12-01，`DEF-20261201-09`）。目标之间**彼此独立**：每个都是独立子进程，
#: 夹具各自落到独立 `tempfile`；除只读仓文件外没有共享。串行跑时 CPU 大半在等子进程 ——
#: 实测串行 **520.7s（历史）/ 563.2s（本轮并发负载下）/ 71 目标**，其中 6 个慢目标
#: （注册表同构 148s / 日更机械 100s / 加密事实层质检 67~77s / 磁盘水位 70~72s / 加密质检 54~57s /
#: 进程树收尾 24s）占 ~74%，其余 60+ 个都 ≤3s。
#: 6 路实测 **171.2s**（4 路 199.3s；长板 `注册表同构判据` 148s 决定下限）；
#: `--jobs N` / `ADATA_SELFTEST_JOBS` 可覆盖；上限 8（再高只是抢内存/IO，收益递减）。
DEFAULT_JOBS = 6
MAX_JOBS = 8

#: 提交顺序：只把**已知最长**的目标提到最前（`TARGETS` 的其余条目仍按登记顺序）。
#: 依据（2026-12-01 实测）：`日更机械 --self-test` **106.5s** 是当前唯一长板，而它登记在第 57 位
#: ⇒ 6 路并发也要白等 ~50s 才起跑，把本域墙钟抬到 ~156s。**只提前这一个**，不做全量 LPT：
#: 2026-12-01 实测全量 LPT（6 个重目标同时点火）会让 `业务层重建` 的 DuckDB 夹具偶发 FAIL
#: （32.4s 假红；单跑 23.9s PASS、5 路负载复跑 39.1s PASS）⇒ 宁可只做最小干预。
#: ⚠️ 这里只影响**谁先占工作线程**；结果的收集与输出仍按 `TARGETS` 登记顺序。
PRIORITY = ("日更机械",)


def _default_jobs() -> int:
    """`--jobs` 缺省值：env `ADATA_SELFTEST_JOBS` 优先，坏值回落缺省，夹在 [1, MAX_JOBS]。"""
    raw = os.environ.get("ADATA_SELFTEST_JOBS")
    try:
        n = int(raw) if raw else DEFAULT_JOBS
    except ValueError:
        n = DEFAULT_JOBS
    return max(1, min(MAX_JOBS, n))


#: (显示名, 脚本, 额外参数)。**顺序即报告顺序**。
#: ⚠️ 这里的每一条都是"门禁跑它时**不带** `--self-test`"的判据（`自检覆盖.py` 会核对两边是否一致）。
TARGETS: list[tuple[str, str, list[str]]] = [
    # 2026-12-01（DEF-20261113-01）：夜间轮心跳台账。带 `--self-test` 的脚本不登记 ⇒
    # `自检覆盖.py` 会点名"写了没人跑"（本仓栽过四次）；收进聚合器 = 每次门禁真跑一遍
    # （6 例：中断判定/收尾过关/反向控制/产物缺失仍告警/同轮只叫一次）。
    ("夜间轮心跳", "夜间轮心跳.py", ["--self-test"]),
    # 2026-12-01（DEF-20261120-07）：定时卡**投递级**执行台账（投递 ≠ 执行）。
    # 带 `--self-test` 不登记 ⇒ `自检覆盖.py` 点名"写了没人跑"；收进聚合器 = 每次门禁真跑一遍
    # （5 例：零回应判红 / 有回合不误报 / 未到窗口 pending / 关掉检测不报 / 台账幂等）。
    ("定时卡执行台账", "定时卡执行台账.py", ["--self-test"]),
    # 2026-12-01（DEF-20261103-01 ③ 防复发）：runs 归档**计划档**（只跑 --plan、记数、判红）。
    # 夜间 02:20 由 tasks.json 的 runs-archive-plan 跑；带 `--self-test` 不登记 ⇒ `自检覆盖.py`
    # 点名"写了没人跑"；收进聚合器 = 每次门禁真跑一遍（8 例：空输出/坏 JSON/缺键/rc≠0/ok=false
    # 全判红 + 0 候选不误判 + 人读在前仍可解析）。
    ("runs归档计划", "runs归档计划.py", ["--self-test"]),
    ("业务层重建", "业务层重建.py", ["--self-test"]),
    ("元数据一致性", "元数据一致性.py", ["--self-test"]),
    ("原始层开关一致性", "原始层开关一致性.py", ["--self-test"]),
    # 2026-11-28：`自检覆盖.py` 当场点名（该脚本 11-26 起带 `--self-test`，但门禁/聚合器/豁免三处都没有它
    # ⇒ 7 例判据从不执行）。实测 rc=0 / 0.5s ⇒ 收进本聚合器（C2 通道）。它自证的是「原始层对拍」
    # 的口径分类：可重建 vs 源侧不可再生、交易日/非交易日的 not_trading_day 短路。
    ("原始层对拍", "原始层对拍.py", ["--self-test"]),
    ("原始层接入", "原始层接入.py", ["--self-test"]),
    ("必驻层体检", "必驻层体检.py", ["--self-test"]),
    ("期货质检", "期货质检.py", ["--self-test"]),
    ("未定义名检查", "未定义名检查.py", ["--self-test"]),
    ("池库体检", "池库体检.py", ["--self-test"]),
    ("仓根洁净度", "仓根洁净度.py", ["--self-test"]),
    ("文本完整性", "文本完整性.py", ["--self-test"]),
    # 2026-11-11（缺陷批次3 · DEF-20261110-67）：**显示宽度单一实现**的对拍判据。
    # 为什么收在这里、不新开一个域：67 的验收只要"判据能跑 + 别新开域"；而 `宽度对拍.py --self-test`
    # 是**超集**（24 探针 金标⟷Python⟷Rust 三方逐字节 + 定义点 ≤2 棘轮 + 4 条旧实现反例必须红），
    # 挂进本聚合器 = 每次门禁真跑一遍；同时满足「自检覆盖」的 C2 通道（不是"写了没人跑"）。
    ("宽度对拍", "宽度对拍.py", ["--self-test"]),
    # 2026-11-18（DEF-20261111-02 / -40 / -37 / -78）：结构棘轮四合一判据。
    # 收在聚合器里 = 每次门禁真跑一遍自检（同时满足「自检覆盖」C2 通道）；
    # 它的**正式扫描**要人显式跑（`分层体检.py`），因为棘轮基线要人 diff 后再落盘。
    ("分层体检", "分层体检.py", ["--self-test"]),
    # 2026-10-22 第二批（`自检覆盖.py` 首跑点名的 9 个）：全部实测 `--self-test` rc=0。
    ("t5_业务层", "t5_业务层.py", ["--self-test"]),
    ("t6_指标库", "t6_指标库.py", ["--self-test"]),
    ("t9_口径回归", "t9_口径回归.py", ["--self-test"]),
    ("缺陷单体检", "缺陷单体检.py", ["--self-test"]),
    ("预设体检", "预设体检.py", ["--self-test"]),
    ("研报质检", "研报质检.py", ["--self-test"]),
    ("决策转订单", "决策转订单.py", ["--self-test"]),
    ("判据自检（本器）", "判据自检.py", ["--self-test"]),
    ("自检覆盖", "自检覆盖.py", ["--self-test"]),
    ("财务可重建性", "财务可重建性.py", ["--self-test"]),
    ("反模式扫描", "反模式扫描.py", ["--self-test"]),
    ("lake元数据体检", "lake元数据体检.py", ["--self-test"]),
    ("陷阱台账", "陷阱台账.py", ["--self-test"]),
    # 2026-10-23 追加（缺陷单 20261020-02 / 20261016-01）：契约兼容性 A 项换探针后的**回退警报器**。
    # 自检第 ⑥⑨ 例专门钉"不许把 status 的 rc 塞回存活判据"（本单根因），第 ⑩ 例钉流路由（A5）。
    # 有它才敢说"这条判据不会悄悄改回旧样子" —— 否则判据回退 + 自检没人跑 = 假安全。
    ("契约兼容性", "契约兼容性.py", ["--self-test"]),
    # 2026-11-22 追加（第 86 域「策略库布局」上线当天）：该域门禁命令跑的是 `--json`
    # （真判据），自检走本聚合器 ⇒ 同时满足「自检覆盖」C2 通道，不会变成"写了自检没人跑"。
    # 它自证的是：绿样本 + 6 个变异（删 spec / 漏参数 / 改默认值 / sha 写 0 /
    # 家族根放扁平 .py / versions 里写 registered）**逐个必须红**。
    ("策略库布局", "策略库布局.py", ["--self-test"]),
    # 2026-10-24 追加：工作区归档台账 ↔ E 盘 junction 一致性判据（8 例，含 5 条负例）。
    ("工作区归档体检", "工作区归档体检.py", ["--self-test"]),
    # 2026-10-26 追加（DEF-20261026-24 / -39）：这两个域原来**没有** `--self-test`，
    # 新判据（A3 全历史 + 缺口账本 / T6 视图年集合 + 冻结基线登记）必须有人自动跑，
    # 否则又变成"判据写了没人调用"（本仓栽过四次：原始层质检自检 / 因子域 --full / 日志自检 / 日更机械自检）。
    ("公告质检", "公告质检.py", ["--self-test"]),
    ("财务质检", "财务质检.py", ["--self-test"]),
    # 2026-10-27（DEF-20261019-05 交付时新增，`自检覆盖.py` 当场点名的那个）：
    # 「派生时点」的 PENDING/FAIL 分类是**判据的判据**（它决定 T5/T8 的红是"未到派生时点"
    # 还是"派生真失败"），自检必须真的跑 —— 否则 PENDING 逻辑坏了没人知道。
    ("派生时点", "_派生时点.py", ["--selftest"]),
    # 2026-10-28（加密业务层重建 P6 收尾，Lead 转办）：事实层域的判据载体。
    # 它的 F0 有 13 例夹具负例（含「基线冒称可重建」「raw_short 被写成 raw 版」「上界被调小」），
    # 不登记进 TARGETS ⇒ 门禁链从不执行它 ⇒ 判据退化成"写了没人跑"（本仓栽过四次）。
    ("加密事实层质检", "加密事实层质检.py", ["--self-test"]),
    # 2026-11-10：**加密账本新鲜度**（lead 派单）—— 判据本体在 `落地\加密事实层.py --check-daysource`，
    # 本行跑的是它的门禁载体自检（红/绿/fail-closed 五例，含"冲突账本比 day_source 新 ⇒ 必红"）。
    # 不登记 ⇒ 域虽在门禁里跑，但**判据自证**没人跑（本仓栽过四次的那类）。
    ("加密账本新鲜度", "加密账本新鲜度.py", ["--self-test"]),
    # 🔴 2026-10-30：日更链 n2c 的载体（`fact_stale` 自动重做）。
    #    它的 `--self-test` 钉住 7 条：按日聚合 / max_days 截断 / **根数变 0 必须报警**
    #    （2026-10-30 那次数据丢失的形态）/ 单元消失 / 范围外单元不管 …
    ("加密事实层自愈", "加密事实层自愈.py", ["--self-test"]),
    # 2026-10-29（质检夜修，IMP-20261029-01）：`自检覆盖.py` 当场点名的那个 —— 内容指纹**有**
    # `--self-test` 旗标，但门禁/聚合器/豁免三处都没有它 ⇒ **它的自检从不执行**。
    # 现实后果不是"少跑一条"，而是：`--self-test` 只测纯函数 classify，写路径的
    # `DOMAINS[domain]` NameError 活了整整一天、⑩e 当天完全没跑（2026-10-29 02:19 实测）。
    # 现在自检含"写路径冒烟"（真跑 process(no_write=False)），登记在这里才有意义。
    ("内容指纹", "内容指纹.py", ["--self-test"]),
    # 2026-11-04（DEF-20261102-03）：门禁「加密重建对拍」域跑的是**真判据**（不带旗标），
    # 它的 `--self-test` 靠本聚合器执行（`自检覆盖.py` 当轮点名的那个）。自检 4 组 16 例钉住：
    # 失败月的 `data` 明细必须并入合计（把 `ok=false` 改回 `continue` ⇒ 立刻红）、拿不到明细才叫
    # "跑不动"、判词与合计同源、**差 1 行的单元必红并点名**。纯构造数据、无库依赖 ⇒ 秒级。
    ("加密重建对拍", "加密重建对拍.py", ["--self-test"]),
    # 🔴 2026-11-10（加密域重构 PLAN §4 **B9**）：`加密质检.py --selftest`（注意拼法是
    #    `--selftest`，**不是** `--self-test`）此前**门禁/聚合器/豁免三处都没有它** ⇒
    #    那 100+ 例自证**从不执行**（PLAN 原文实测："它今天不在 19 个目标里" = 写了没人跑那一族）。
    #    本轮 B9 给它新增 4 例：只给 8 张表 ⇒ C1 必红 / 11 张齐备 ⇒ C1 PASS /
    #    `period_h=3` ⇒ C18c 必红 / 合法周期 ⇒ PASS。登记在这里 = 让它们真的每轮跑一次。
    #    ⚠️ 为什么不能靠门禁那条命令带旗标：`--selftest` 是"只跑自检、不跑真判据"，
    #    塞进「加密域质检」域 = 用自检顶掉真判据 = 放宽（本文件重复 4 次的老坑）。
    ("加密质检", "加密质检.py", ["--selftest"]),
    # 2026-10-30（B1）：`--affect` 的推导器 —— 它是"少跑"的唯一开关，4 例纯函数自检**必须**有人跑
    # （fail-closed 一旦失效，"未登记路径"会被静默当成"没影响" ⇒ 漏检而不自知）。
    # 本条是 `自检覆盖.py` 当轮点名的产物（它抓到"有旗标但没人跑"）。
    ("影响面", "影响面.py", ["--self-test"]),
    # ── 2026-10-30（B3a）：把「（自检）」独立域收进本聚合器 ────────────────────────
    # 目的：门禁域数瘦身（每个自检域都是 GATES 里一行），**判据一条都不减少** ——
    # 原来 = 门禁跑 N 个域各带 --self-test；现在 = 本聚合器跑 N 个目标，仍在每轮门禁里执行。
    # 收益是可读性（门禁表少 17 行）+ 避免"自检域/主域"两套命名；成本不变（同一条自检照样跑）。
    ("CLI体检", "CLI体检.py", ["--self-test"]),
    ("共享层边界", "共享层边界.py", ["--self-test"]),
    ("加密源", "_cryptosrc.py", ["--self-test"]),
    ("原始层质检", "原始层质检.py", ["--self-test"]),
    ("孤儿进程", "孤儿进程.py", ["--self-test"]),
    # 🔴 2026-11-19（原始层质检孤儿事故）：**进程树收尾**（`scripts\v2\进程树.py`，唯一实现）。
    #    事故：rawbackfill b2 超时 rc=124 后，两个 `原始层质检.py --json` 活到 07:41，
    #    其中一个烧了 113,572 CPU 秒（≈8 核 3h50m），根因 = `kill()` 只杀直接子进程 +
    #    父进程被裸杀时没有任何 Python 代码有机会清理。修法 = Job Object(KILL_ON_JOB_CLOSE)。
    #    自检**真起**"父→子→孙"三臂：`kill_tree` 收树 / `run()` 超时收树 / **裸杀父后子与孙 15s 内消失**；
    #    外加**对照组**（子进程带 `ADATA_NO_PROC_JOB=1` ⇒ 孙辈应当活着）——
    #    撤掉修复 ⇒ 守护臂与对照组行为相同 ⇒ 这条自检当场变红（有牙，不是自证）。
    ("进程树收尾", "进程树.py", ["--self-test"]),
    ("实盘容器体检", "实盘容器体检.py", ["--self-test"]),
    ("技能体检", "技能体检.py", ["--self-test"]),
    ("挂载硬编码收敛", "挂载硬编码收敛.py", ["--self-test"]),
    ("日志质检", "日志质检.py", ["--self-test"]),
    ("日更自动化体检", "日更自动化体检.py", ["--self-test"]),
    ("架构边界", "架构边界.py", ["--self-test"]),
    ("注册表同构判据", "注册表同构判据.py", ["--self-test"]),
    ("磁盘水位", "磁盘水位.py", ["--self-test"]),
    ("跨域写登记", "跨域写登记.py", ["--self-test"]),
    ("门禁可信度", "门禁可信度.py", ["--self-test"]),
    ("日更机械", "日更机械.py", ["--self-test"]),
    ("路径单一来源", "路径.py", []),          # 无旗标：直接跑它自己就是自检
    ("数据量级合理性", "量级合理性.py", ["--self-test"]),   # B3a：删掉自检域后收进聚合器
    # 🔴 2026-11-01（`DEF-20261101-01`，Lead 点名登记）：**加密账本两层判据**。
    #    `落地\加密重建.py --self-test-ledger` 钉三条：造事故现场（unit=2881 / 明细 26 只 = 90）
    #    必红 · `--fix-ledger` 修后必绿**且 unit 不许被改小**（Lead 强调的唯一判据）· 再删 3 行必红。
    #    为什么不登记全量 `--self-test`：实测 **229s**，紧贴本聚合器的单目标超时 300s
    #    ⇒ 一台机器忙一点就变成"超时红"的脆弱判据。快档实测 **2s**，判据一条不少。
    ("加密重建账本", "加密重建.py", ["--self-test-ledger"]),
    # 🔴 2026-11-12（`DEF-20261111-19` 的**复发机制**）：`land_symbol_meta` 原先只写明细层
    #    （`mark()` 只写 `granularity='symbol'`），unit 行全靠事后手工 `--fix-ledger` 补
    #    ⇒ 每落地一次 symbol_meta、次日 C6b 必红（11-01/11-10/11-11 三次时间戳可见）。
    #    修法 = 新增 `mark_symbol_meta` 同事务写两层 + 写后读回；回归**写在该脚本自己的
    #    `--self-test` ⑬l**（6 例：落地即写 unit / 同日幂等仍 1 条 / 明细 0 行不造 unit /
    #    真判据 `c6b_ledger_hierarchy` 三极性：修好绿、伪造 rows 红、删 unit 红）。
    #    为什么要在这里登记：⑬l 是本轮**唯一**钉住该回归的用例，不登记 = 写了没人跑
    #    （本文件存在的理由）。实测 `--self-test` **1.8s / rc=0**（纯内存 DuckDB，不连 lake）。
    ("加密日更自检", "加密日更.py", ["--self-test"]),
    # 🔴 2026-11-06（治理三件·件1）：`交付口径体检.py`（03:00 复盘轮 04:03 新建，`--self-test` 判 A2 频率迁移
    #    口径 + A3 交付必含「总收益/月度热力图」）此前**门禁/聚合器/豁免三处都没有它** ⇒ 它的自检从不执行
    #    （`自检覆盖.py` 当场点名）。它判的是**老板连问两次**的那两项交付要素，判据腐烂代价极高。
    #    实测 `--self-test` 纯临时目录夹具、秒级 rc=0（A2 三例 + A3 五例，正例绿/负例红都有）。
    #    互锁：`自检覆盖.py::_self_test` 第 ⑧⑨ 例钉住"**删掉本行 ⇒ 自检覆盖必须红**"。
    ("交付口径体检", "交付口径体检.py", ["--self-test"]),
    # 🔴 2026-11-07（`REQ-20261107-09` 文档同步轮）：`文档守卫.py` 本轮**新加**了 `--self-test`
    #    （9 例：D1 声明作用域收窄 / D2 排除 dsh_sessions+logs / 三根去重 / 值级判漂移 /
    #      中文数字同值 / known_legit 复用 / 声明方缺失 fail-closed），但加完没登记
    #    ⇒ `自检覆盖.py` 当轮判红：「有自检旗标，但门禁/聚合器/豁免三处都没有它 ⇒ 它的自检从不执行」。
    #    这条互锁**实测有效**：本轮全量门禁 `--full --yes` 就是靠它抓到的（rc=1，点名 文档守卫.py）。
    ("文档守卫", "文档守卫.py", ["--self-test"]),
    # 🔴 2026-11-08：**会话异常体检**（零回应判据，新建）—— 它判"用户问了助手一条都没回"，
    #    而那类会话**自己没有出口**（4 段实测全在 11-05~11-07，且没有任何红灯）。
    #    自检 8 例：人造零回应必被抓 / 正常人必过 / **轨迹 0 字节但助手有回复不判红**（反误伤，
    #    任务书初稿的字面口径会造 19 条假红）/ 窗口对拍（--days 3 vs --all）/ 归档坏必红。
    #    互锁：`自检覆盖.py::_self_test` ⑪ 钉住"门禁扫描面里有它、且被本聚合器覆盖"。
    ("会话异常体检", "会话异常体检.py", ["--self-test"]),
    # 🔴 2026-11-08：**沟通台账**（幕僚唯一的写操作载体）。它的 `--self-test` **此前没有任何
    #    门禁/聚合器在跑**（`自检覆盖.py::SCAN_DIRS` 不含 `scripts/v2` 根）—— 与"判据腐烂"同族。
    #    起因：11-07 03:00 轮实测「Only the last --dispatch was recorded」⇒ 本轮修 `_parse_opts`
    #    支持可重复旗标；**只修不登记 = 下一轮会被改回去而没人知道**（本文件存在的理由）。
    #    自检 23 例，新增 4 例钉死"3 条 --dispatch 全部落盘"与"第 2 条非法 ⇒ 逐字节未变"。
    ("沟通台账", "沟通台账.py", ["--self-test"]),
    # 🔴 2026-11-12：**数据水位（九域）**（老板当日原话「所有的数据都更新得正常呀！」）。
    #    门禁里跑的是真判据（不带 --self-test），本行负责跑它的自检 —— 16 例纯函数：
    #    A 股 19:30 前后/周末、crypto 08:15 前后（UTC-1/-2）、rep 23:30 前后、fin 四个报告期
    #    截止+宽限、交易日落后计数、**stub 只能改旧（比实测新必须抛错）**、判定阈值。
    #    为什么要登记：它的 "可证伪" 全靠 stub 单调性，那条一坏就会有人拿 --stub 把红刷成绿。
    ("数据水位", "数据水位.py", ["--self-test"]),
    # 🔴 2026-11-12（`DEF-20261112-12` 产能账）：门禁不跑它（它是**日报表**，不是闸），
    #    接入点 = `日更机械.py --plan` 与每次 phase 启动时的一行摘要；本行负责跑 11 例自检：
    #    1.2× 判超 / 0.8× 判过 / 对拍 12.5% 过与 25% 红 / **反证桩「需求=2×预算 ⇒ 判红点名」**
    #    / 未知域 KeyError / 预算取 min(Σ步超时, 任务超时) / skipped 轮不算完整轮 /
    #    **p90 近邻秩**（`[70,71,72,73,900]` ⇒ p50=72 平静、p90=900 必红 —— 2026-11-12 Lead
    #    当场纠正"六天里三天贴线、一天被杀，账却说 0.853 安全"，中位数把尾部吃掉了）/
    #    **被杀轮计入超预算**（`killed_runs>0` ⇒ over）。
    #    为什么要登记：账面数字一旦失真，超支就会重新退化成 rc=124 的"莫名被杀"。
    ("产能账", "产能账.py", ["--self-test"]),
    # 🔴 2026-11-18（`DEF-20261118-04`）：`加密覆盖自愈.py` 本轮**新增**离线自检（5 例：
    #    内层 `subprocess.TimeoutExpired` 必须不抛栈 + 计入 `got["timeout"]` + rc=1），
    #    但加完没登记 ⇒ `自检覆盖.py` 当轮判红：「有自检旗标，但门禁/聚合器/豁免三处都没有它
    #    ⇒ 它的自检从不执行」。与 2026-11-07 `文档守卫.py` 同族事故（写了自检没人跑）。
    #    为什么必须登记而不是豁免：它的自检钉的正是「超时被当成通过」这种静默变绿，
    #    那条一旦回退，b6 会重新在 300s 被砍时抛栈崩掉整步而没人知道。
    #    互锁：`自检覆盖.py::_self_test` 钉住"删掉本行 ⇒ 自检覆盖必须红"。
    ("加密覆盖自愈", "加密覆盖自愈.py", ["--self-test"]),
    # 🔴 2026-12-01（`DEF-20261128-02` ④ 交付漏登记）：**加密结算次数对拍**（funding 单点缺口的新判据）。
    #    带 `--self-test` 却没登记 ⇒ `自检覆盖.py` 当轮判红「有自检旗标，但门禁/聚合器/豁免三处都没有它
    #    ⇒ 它的自检从不执行」（与 11-07 `文档守卫.py`、11-18 `加密覆盖自愈.py` 同族事故）。
    #    为什么必须登记而不是豁免：它钉的正是「**取不到源 ≠ 通过**」（源侧 400/超时记 nodata、退出码 3），
    #    这条一旦回退，funding 缺口会重新退化成"每天红一次没人看得懂"，或者被当成绿。
    #    自检 9 例：半开日窗剔次日 00:00 / 库缺判红点名 / 库多只 WARN / 同 ts 费率不同只报 /
    #    nodata 不判绿 / 幂等。
    ("加密结算次数对拍", "加密结算次数对拍.py", ["--self-test"]),
    # 🔴 2026-12-06（`DEF-20261205-01` 阶段 A 合入）：**TradFi质检.py**（新域 TradFi 永续的第 10 个 lake）。
    #    它带 `--self-test`（12 例：元数据双向差集 / 零成交会话语义 / 首根 / 周末 / 归档 ticker 复用 /
    #    crypto 不被污染）却没登记 ⇒ 合入当轮门禁「自检覆盖」判红：「有自检旗标，但门禁/聚合器/豁免
    #    三处都没有它 ⇒ 它的自检从不执行」（与 11-07 `文档守卫.py`、11-18 `加密覆盖自愈.py`、
    #    12-01 `加密结算次数对拍.py` 同族事故）。
    #    为什么登记而不是给它单开一个「（自检）」域：`自检覆盖.py` 的取舍已写明 —— 每个自检脚本单开一域
    #    会把约定膨胀成 20 条，走 C2 聚合器（一个域跑全部自检）。
    ("TradFi 域质检", "TradFi质检.py", ["--self-test"]),
    # 🔴 2026-12-20（DEF-20261220-01）：**调度引擎存活**（门禁域跑 `--json` 真判据；自检走本聚合器 C2）。
    #    自检 9 例：正例 PASS / runs 30h 前红 / 24h 边界两侧（23.9 过、24.1 红）/ engine.lock pid 死红 /
    #    缺锁红 / 缺 runs.jsonl 红（fail-closed）/ pid_alive 正反。为什么必须登记：`自检覆盖.py` 点名
    #    "有自检旗标但没人跑" ⇒ 它的"能变红的负例"就没人复核；而它是本域唯一的可证伪证据。
    ("调度引擎存活", "调度引擎存活.py", ["--self-test"]),
    # 🔴 2026-12-20（随上条一并点名）：**重活前置检查**（2026-12-15 建，自检 10 例）一直没登记 ⇒
    #    `自检覆盖.py` 当轮点名。收进聚合器（C2）= 每次门禁跑一遍它的解析/verdict 夹具。
    ("重活前置检查", "重活前置检查.py", ["--self-test"]),
]


def _resolve(script: str) -> Path:
    r"""脚本定位：`质检\` → `策略契约\` → `scripts\v2\` → `落地\`（B3a/2026-11-01 扩）。

    `落地\` 是 2026-11-01 加的（`DEF-20261101-01`）：`加密重建.py` 在 `scripts\v2\落地\`，
    不扩这一档登记进 TARGETS 也跑不起来（`_resolve` 找不到 ⇒ 整条判据静默变 SKIP）。
    """
    for p in (QC / script,
              ROOT / "scripts" / "v2" / "策略契约" / script,
              ROOT / "scripts" / "v2" / script,
              ROOT / "scripts" / "v2" / "落地" / script):
        if p.exists():
            return p
    return QC / script


# ── ④d 扩面：`subprocess.*(text=True)` 缺 `encoding=` 的三块盲区（DEF-20261027-07）─────
# 🔴 为什么这条判据在我们这个文件里（而不是待在 `复盘.py` 里）：
#   2026-10-27 03:10 的 ④d（`复盘.py::scan_text_encoding`）只扫 `scripts\v2\**\*.py`，
#   而它的覆盖率被三块空白吃掉，**却输出"0 处"**（= 绿得像全覆盖）：
#     ① `functools.partial(subprocess.run, text=True)` 的间接引用（AST 里 func 不是直接的 subprocess.X）；
#     ② 参数**从调用方透传**（`def _run(cmd, **kw): return subprocess.run(cmd, **kw)`）—— 只能 WARN；
#     ③ 不在 `scripts\v2` 下的 Python（`apps\strategy\**` 改得比 scripts 还频繁、`apps\live(_crypto)`）。
#   ⇒ 这里把同一判据做成**扩面版**（AST 静态、0 网络、秒级），盖住 ①②③ 的可静态判定部分，
#   并**必须**把扫描根与不覆盖清单打出来（绿要有明确含义）。`复盘.py` 换成本函数只需一行（见 docstring 末）。
_SUB_FNS = ("run", "Popen", "check_output", "call", "check_call")
SCAN_ROOTS = ("scripts/v2", "apps/strategy", "apps/live", "apps/live_crypto", "scripts")
#: ④d 明确**不覆盖**的范围（打印出来，让"绿"有边界；不要假装全覆盖）
UNCOVERED = (
    "动态取函数（`getattr(subprocess, name)` / 别名再赋值超过一跳）",
    "`**kw` 由调用方透传（静态判不出 ⇒ 只 WARN，不判红）",
    "非 .py 的解码路径（`.ps1`/`.cmd`/`.sh` 里的管道编码）",
    "第三方库内部自己 call 子进程",
)


def scan_text_encoding_wide(root: Path = ROOT, roots=SCAN_ROOTS) -> dict:
    r"""扫**扩面**后的 `text=True` 缺 `encoding=` 反模式。

    返回 `{scanned, roots, strong, weak, uncovered}`：
      · `strong` —— 能静态证实的（直接调 subprocess.* / `functools.partial(subprocess.X, text=True)`
        / `from subprocess import run as _r` 别名）⇒ **判红**；
      · `weak`   —— `**kw` 透传或 `text=<变量>`：无法静态判定，**只 WARN**（"没扫到" ≠ "没风险"）；
      · `scanned` —— 分母（看了多少个 .py），没有分母的判据会腐烂成"0 处 = 安全"。
    机理（2026-10-26 实测，不是理论）：Windows 下 `text=True` 缺省按 locale（cp936）解码子进程输出；
    子进程吐 UTF-8 时 `subprocess` 的 `_readerthread` 抛 `UnicodeDecodeError`，**主流程只看到空读数**。
    """
    strong: list[str] = []
    weak: list[str] = []
    scanned = 0
    import ast

    seen: set = set()
    for r in roots:
        base = root / r
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*.py")):
            key = p.resolve()
            if key in seen:
                continue
            seen.add(key)
            scanned += 1
            try:
                src = p.read_text(encoding="utf-8", errors="replace")
                tree = ast.parse(src)
            except (OSError, SyntaxError):
                continue                 # 读不了/语法错的文件归别的域管（这里不重复判）
            rel = p.relative_to(root).as_posix()
            # 模块别名：`import subprocess as sp`；函数别名：`from subprocess import run as _r`
            mod_alias, fn_alias = {"subprocess"}, set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for al in node.names:
                        if al.name == "subprocess" and al.asname:
                            mod_alias.add(al.asname)
                elif isinstance(node, ast.ImportFrom) and (node.module or "") == "subprocess":
                    for al in node.names:
                        if al.name in _SUB_FNS:
                            fn_alias.add(al.asname or al.name)
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                fn = node.func
                is_direct = False
                if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name):
                    is_direct = fn.value.id in mod_alias and fn.attr in _SUB_FNS
                elif isinstance(fn, ast.Name):
                    is_direct = fn.id in fn_alias
                if is_direct:
                    kw = {k.arg: k.value for k in node.keywords if k.arg}
                    passthru = any(k.arg is None for k in node.keywords)
                    if "text" not in kw and not passthru:
                        continue
                    if "encoding" in kw:
                        continue
                    if "text" in kw and isinstance(kw["text"], ast.Constant) and kw["text"].value is False:
                        continue
                    if "text" in kw and isinstance(kw["text"], ast.Constant) and kw["text"].value is True:
                        strong.append("%s:%d" % (rel, node.lineno))
                    else:
                        weak.append("%s:%d（`text=` 非字面量 或 `**kw` 透传 ⇒ 判不出）"
                                    % (rel, node.lineno))
                    continue
                # `functools.partial(subprocess.run, text=True)`（① 的形态）
                if isinstance(fn, ast.Attribute) and fn.attr == "partial":
                    for arg in node.args:
                        sub = False
                        if isinstance(arg, ast.Attribute) and isinstance(arg.value, ast.Name):
                            sub = arg.value.id in mod_alias and arg.attr in _SUB_FNS
                        elif isinstance(arg, ast.Name):
                            sub = arg.id in fn_alias
                        if not sub:
                            continue
                        kw = {k.arg: k.value for k in node.keywords if k.arg}
                        if "text" in kw and "encoding" not in kw:
                            if isinstance(kw["text"], ast.Constant) and kw["text"].value is False:
                                continue
                            strong.append("%s:%d（functools.partial 绑定 text=True 未给 encoding）"
                                          % (rel, node.lineno))
    return {"scanned": scanned, "roots": list(roots), "strong": sorted(set(strong)),
            "weak": sorted(set(weak)), "uncovered": list(UNCOVERED)}


def _self_test() -> int:
    """聚合器自检（**16 例**）：①~③ 证明"子进程 rc 非 0 ⇒ 本域红"没写反；
    ④~⑨ 是 ④d 扩面判据的**正反例**（DEF-20261027-07 的验收判据：partial / 透传各一个夹具，
    判据必须报出来；带 `encoding=` 与 `text=False` 必须不报）；
    ⑩~⑫ 钉「超时必须留下诊断」（2026-11-06 b4 两红归因：旧实现超时只说"超时 >300s"，
    目标内部跑到哪一步全丢 ⇒ 归因被迫另写探针）——把 `_run_one` 改回
    `subprocess.run(capture_output=True)` 并丢掉 `exc.stdout` ⇒ ⑪ 立刻红（实测该异常里
    确实带着 `b'PROGRESS-MARKER\\r\\n'`，只是旧代码没读它）。
    """
    import tempfile
    checks: list[tuple[str, bool, str]] = []
    with tempfile.TemporaryDirectory() as td:
        ok_py = Path(td) / "ok.py"
        ok_py.write_text("raise SystemExit(0)\n", encoding="utf-8")
        bad_py = Path(td) / "bad.py"
        bad_py.write_text("raise SystemExit(1)\n", encoding="utf-8")
        r_ok, _ = _run_one("OK", str(ok_py), [], 60)
        r_bad, _ = _run_one("BAD", str(bad_py), [], 60)
        checks.append(("① 子进程 rc=0 ⇒ 判过", r_ok["ok"], f"rc={r_ok['rc']}"))
        checks.append(("② 子进程 rc=1 ⇒ 判红", not r_bad["ok"], f"rc={r_bad['rc']}"))
        r_missing, _ = _run_one("MISSING", str(Path(td) / "nope.py"), [], 60)
        checks.append(("③ 脚本不存在 ⇒ 判红（不许静默跳过）", not r_missing["ok"], r_missing["tail"][:40]))

        # ── ④d 扩面判据的正反例（真造 .py 文件，真跑 scan_text_encoding_wide）──────────
        root = Path(td) / "repo"
        (root / "scripts" / "v2").mkdir(parents=True)
        (root / "apps" / "strategy").mkdir(parents=True)

        def _w(rel: str, body: str) -> None:
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body, encoding="utf-8")

        _w("scripts/v2/_ok_enc.py",
           'import subprocess\nsubprocess.run(["cmd"], text=True, encoding="utf-8")\n')
        _w("scripts/v2/_ok_bytes.py", 'import subprocess\nsubprocess.run(["cmd"], text=False)\n')
        _w("scripts/v2/_bad_partial.py",
           'import functools, subprocess\n_run = functools.partial(subprocess.run, text=True)\n')
        _w("apps/strategy/_bad_passthru.py",
           'import subprocess\ndef _run(cmd, **kw):\n    return subprocess.run(cmd, **kw)\n')
        _w("apps/live/_bad_direct.py", 'import subprocess\nsubprocess.check_output("x", text=True)\n')
        got = scan_text_encoding_wide(root)
        st = "\n".join(got["strong"])
        wk = "\n".join(got["weak"])
        checks.append(("④ ④d：带 encoding= ⇒ 不报（正例）",
                       "_ok_enc.py" not in st and "_ok_enc.py" not in wk, st[:60]))
        checks.append(("⑤ ④d：text=False ⇒ 不报（正例）",
                       "_ok_bytes.py" not in st and "_ok_bytes.py" not in wk, st[:60]))
        checks.append(("⑥ ④d：`functools.partial(subprocess.run, text=True)` ⇒ 判红（盲区①，正例）",
                       "_bad_partial.py" in st, st[:60]))
        checks.append(("⑦ ④d：`**kw` 透传 ⇒ 至少 WARN（盲区②，判不出≠没风险）",
                       "_bad_passthru.py" in wk, wk[:60]))
        checks.append(("⑧ ④d：`apps/web` 之外的 `apps/**` 也被扫到（盲区③，正例）",
                       "_bad_direct.py" in st, st[:60]))
        checks.append(("⑨ ④d：分母必报 —— `scanned` = 真扫到的 .py 数（5 个夹具）",
                       got["scanned"] == 5, f"scanned={got['scanned']}"))

        # ── ⑩~⑫ 超时诊断（2026-11-06 b4 两红归因）──────────────────────────────────
        # 夹具 = 先打一行标记再睡死 ⇒ 超时后必须能读回那行标记（旧实现读不回 ⇒ ⑪ 红）。
        hang_py = Path(td) / "hang.py"
        hang_py.write_text("import sys, time\n"
                           "print('PROGRESS-MARKER', flush=True)\n"
                           "time.sleep(60)\n", encoding="utf-8")
        _h0 = time.time()
        r_hang, _ = _run_one("HANG", str(hang_py), [], 2)
        _h_wall = round(time.time() - _h0, 1)
        checks.append(("⑩ 超时 ⇒ rc=124 / ok=False（不许被当成通过）",
                       r_hang["rc"] == 124 and r_hang["ok"] is False, r_hang["tail"][:60]))
        checks.append(("⑪ 超时仍留下被杀前的最后一行（诊断；改回 capture_output 即红）",
                       "PROGRESS-MARKER" in r_hang["tail"], r_hang["tail"][:80]))
        # ⑫ 防"超时反而挂死"：kill 后不许再等管道 EOF（Windows 孙进程持有管道时旧实现会挂）
        checks.append(("⑫ 超时后按时返回（2s 超时 ⇒ ≤15s 墙钟；挂死即红）",
                       _h_wall <= 15.0, f"{_h_wall}s"))

        # ── ⑬~⑯ 并发调度（2026-12-01，DEF-20261201-09）──────────────────────────────
        # 钉的只有一件事：**并发只改调度、不改判据** —— 顺序/数量/rc 必须与串行版逐字一致，
        # 且必须真的并行（把 `_run_all` 改回串行 for 循环 ⇒ ⑭ 立刻红）。
        import threading
        fake = [(f"T{i}", f"t{i}.py", []) for i in range(4)]
        st = {"inflight": 0, "peak": 0}
        _lk = threading.Lock()

        def _fake(t):
            with _lk:
                st["inflight"] += 1
                st["peak"] = max(st["peak"], st["inflight"])
            try:
                time.sleep(0.05)
                bad = t[0] == "T1"
                return {"name": t[0], "script": t[1], "rc": 1 if bad else 0,
                        "ok": not bad, "tail": "", "secs": 0.05}
            finally:
                with _lk:
                    st["inflight"] -= 1

        got_p = _run_all(fake, 4, 60, runner=_fake)
        checks.append(("⑬ 并发调度：结果与登记**同序**、一条不丢（4 条全回）",
                       [r["name"] for r in got_p] == [t[0] for t in fake],
                       "".join(r["name"] for r in got_p)))
        checks.append(("⑭ 并发调度：jobs=4 确实并行（峰值在飞 ≥2；串行实现 ⇒ 红）",
                       st["peak"] >= 2, f"peak={st['peak']}"))

        st2 = {"inflight": 0, "peak": 0}

        def _fake1(t):
            with _lk:
                st2["inflight"] += 1
                st2["peak"] = max(st2["peak"], st2["inflight"])
            try:
                time.sleep(0.02)
                return {"name": t[0], "script": t[1], "rc": 0, "ok": True,
                        "tail": "", "secs": 0.02}
            finally:
                with _lk:
                    st2["inflight"] -= 1

        got_s = _run_all(fake, 1, 60, runner=_fake1)
        checks.append(("⑮ jobs=1 退化串行：峰值在飞 == 1 且顺序不变（不偷偷并发）",
                       st2["peak"] == 1 and [r["name"] for r in got_s] == [t[0] for t in fake],
                       f"peak={st2['peak']}"))
        checks.append(("⑯ 失败穿透：并发不吞红（第 2 条 ok=False 原样返回，其余 ok）",
                       len(got_p) == 4 and not got_p[1]["ok"]
                       and all(r["ok"] for i, r in enumerate(got_p) if i != 1),
                       f"ok={[r['ok'] for r in got_p]}"))
    ok = 0
    print(f"【{COMMAND} 自检】{len(checks)} 例")
    for name, passed, detail in checks:
        print(("  ✓ " if passed else "  ✗ ") + name + (f"   [实际] {detail}" if detail else ""))
        ok += bool(passed)
    print(f"自检：{ok}/{len(checks)} 通过")
    return 0 if ok == len(checks) else 1


#: 超时后 kill 子进程、再等它的宽限（秒）。**子进程已 TerminateProcess**，等的是句柄回收，
#: 不可能是"等它跑完"；给不到就放弃（读数照样返回，绝不把判据挂死）。
KILL_GRACE_S = 30


def _run_one(name: str, script: str, args: list[str], timeout: int) -> tuple[dict, float]:
    r"""跑一个目标，**超时也要留下"跑到哪儿"**。

    🔴 2026-11-06（b4 两红归因）实测：`日更机械` 目标在 04:09 的全量门禁里撞 300s 超时，
    而旧实现超时后只回一句「超时 >300s」——**目标内部跑到第几项、卡在哪一步，全丢**
    （旧代码的 `except subprocess.TimeoutExpired` 分支把 `exc.stdout` 直接扔了；Windows 上
    `run()` 其实已经 `communicate()` 过一次并把它塞进了异常 ⇒ 信息**拿到了却被丢弃**）
    ⇒ 归因只能靠另写探针。现在改成**两个临时文件**接 stdout/stderr：`kill()` 之后照样能读回
    子进程已写出的字节。

    为什么不是"只读 `TimeoutExpired.stdout`"：Windows 上 `subprocess.run` 的超时分支会
    再 `communicate()` 一次等**管道 EOF**（见 CPython `subprocess.run` 源码注释），而它杀掉的
    只是直接子进程 —— **孙进程若继承了管道句柄，那个 EOF 永远不来** ⇒ 300s 超时会退化成
    "无限挂"。落文件不依赖 EOF（写完就能读），比两条路都更不容易挂。

    ⚠️ 语义**一点没放宽**：超时仍然 `rc=124 / ok=False`，`tail` 仍以原来那句开头
    （台账/报告/复盘都按这句话认"超时"），只是**在后面补一行诊断**。
    """
    p = Path(script)
    t0 = time.time()
    if not p.exists():
        return ({"name": name, "script": script, "rc": None, "ok": False,
                 "tail": "脚本不存在", "secs": 0.0}, 0.0)
    import tempfile
    with tempfile.TemporaryFile() as fo, tempfile.TemporaryFile() as fe:
        try:
            pr = subprocess.Popen([PY, str(p), *args], stdout=fo, stderr=fe, cwd=str(ROOT))
        except OSError as e:                                       # 解释器/权限问题
            return ({"name": name, "script": p.name, "rc": None, "ok": False,
                     "tail": f"启动失败（{type(e).__name__}: {str(e)[:70]}）",
                     "secs": round(time.time() - t0, 1)}, time.time() - t0)
        timed_out = False
        try:
            rc = pr.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            rc = None
            try:
                pr.kill()                       # Windows = TerminateProcess（只杀直接子进程）
            except OSError:
                pass
            try:
                pr.wait(timeout=KILL_GRACE_S)
            except subprocess.TimeoutExpired:
                pass
        secs = round(time.time() - t0, 1)
        fo.seek(0)
        fe.seek(0)
        out = fo.read().decode("utf-8", "replace").strip().split("\n")
        err = fe.read().decode("utf-8", "replace").strip().split("\n")
    lines = [x for x in (out + err) if x.strip()]
    if timed_out:
        last = lines[-1] if lines else ""
        tail = f"超时 >{timeout}s（该目标没跑完，不是通过）"
        tail += (f"；被杀前最后一行：{last[:110]}" if last
                 else "；被杀前**零输出**（还在导入/刚起）")
        return ({"name": name, "script": p.name, "rc": 124, "ok": False,
                 "tail": tail[:200], "secs": secs}, time.time() - t0)
    tail = out[-1] if out and out[-1] else (err[-1] if err else "")
    return ({"name": name, "script": p.name, "rc": rc, "ok": rc == 0,
             "tail": tail[:160], "secs": secs}, time.time() - t0)


def _line(r: dict) -> str:
    """人读行（**单一实现**）：串行与并发两条路径共用，保证输出逐字相同。"""
    mark = "✓" if r["ok"] else "✗"
    return f"  {mark} {r['name']:20s} rc={str(r['rc']):4s} {r['secs']:5.1f}s  {r['tail']}"


def _run_all(targets, jobs, timeout, *, runner=None, on_result=None) -> list:
    r"""按 `TARGETS` 的**登记顺序**跑（`jobs` 路并发），返回等长、同序的结果。

    🔴 这是**调度**改动，判据一条不改（`DEF-20261201-09`）：
      · 每个目标仍是独立子进程 + 自己的 `--timeout`，rc/超时/「脚本不存在」全由 `_run_one` 原样给出；
      · 结果按登记顺序 `futures[i].result()` 依次取 ⇒ 人读行序与 JSON `data.results` 顺序不变；
      · 提交顺序 = `PRIORITY` 里的长板先起、其余按登记顺序（只影响谁先占线程；结果仍按登记顺序）；
      · `jobs<=1` 或只有 1 个目标 ⇒ 走**完全串行**（今天的路径原样保留，回归/排障可用）。

    为什么用线程而不是进程：`_run_one` 的活是 `Popen().wait()`（在 C 层释放 GIL），线程池足够，
    且不必把 `TARGETS` / 自检状态序列化到子进程。`runner` / `on_result` 只给自检注入。
    """
    if runner is None:
        def runner(t):
            return _run_one(t[0], str(_resolve(t[1])), t[2], timeout)[0]
    out: list = [None] * len(targets)
    emit = on_result or (lambda _i, _r: None)

    def _finish(i, r):
        out[i] = r
        emit(i, r)

    n = max(1, min(int(jobs), len(targets) or 1))
    if n <= 1:
        for i, t in enumerate(targets):
            _finish(i, runner(t))
        return out
    from concurrent.futures import ThreadPoolExecutor
    #: 提交顺序 = `PRIORITY` 里的长板先起，其余按 `TARGETS` 登记顺序（最小干预，见 `PRIORITY` 注释）。
    head = [i for i, t in enumerate(targets) if t[0] in PRIORITY]
    order = head + [i for i in range(len(targets)) if i not in set(head)]
    with ThreadPoolExecutor(max_workers=n) as ex:
        futs = {i: ex.submit(runner, targets[i]) for i in order}
        for i in range(len(targets)):
            _finish(i, futs[i].result())
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=COMMAND)
    ap.add_argument("--json", action="store_true", help="envelope schema=1")
    ap.add_argument("--self-test", action="store_true", help="聚合器自检（16 例）")
    ap.add_argument("--only", help="只跑这些目标（逗号分隔显示名）")
    ap.add_argument("--timeout", type=int, default=300, help="单目标超时秒（默认 300）")
    ap.add_argument("--jobs", type=int, default=_default_jobs(),
                    help=f"并发目标数（默认 {DEFAULT_JOBS}，上限 {MAX_JOBS}；1 = 串行）")
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return 0 if e.code in (0, None) else 2

    if a.self_test:
        return _self_test()

    only = {x.strip() for x in (a.only or "").split(",") if x.strip()}
    if only:
        unknown = only - {n for n, _, _ in TARGETS}
        if unknown:
            print(f"✗ --only 里有不认识的目标：{sorted(unknown)}；"
                  f"可用：{[n for n, _, _ in TARGETS]}", file=sys.stderr)
            return 2
    targets = [t for t in TARGETS if not only or t[0] in only]

    jobs = max(1, min(MAX_JOBS, int(a.jobs or 1)))
    if jobs > 1:
        print(f"  ⚡ 并发 {jobs} 路（目标仍是独立子进程；`--jobs 1` = 串行）")
    results = _run_all(targets, jobs, a.timeout,
                       on_result=lambda _i, r: print(_line(r)))

    # ④d **扩面**（DEF-20261027-07）：扫描根与不覆盖清单**先打印**，再报读数 ——
    # 让"④d 绿"有明确含义，而不是"只扫了 scripts\v2 所以绿"。
    wide = scan_text_encoding_wide(ROOT)
    print(f"  ④d 扩面：roots={list(wide['roots'])} 扫描 {wide['scanned']} 个 .py ⇒ "
          f"判红 {len(wide['strong'])} 处 / 判不出(只 WARN) {len(wide['weak'])} 处")
    print(f"      不覆盖：{'；'.join(wide['uncovered'])}")
    for x in wide["strong"][:8]:
        print(f"      ✗ {x}")
    for x in wide["weak"][:8]:
        print(f"      ⚠ {x}")
    wide_bad = bool(wide["strong"])
    if wide_bad:
        results.append({"name": "④d(扩面)", "script": "判据自检.scan_text_encoding_wide",
                        "rc": 1, "ok": False,
                        "tail": f"text=True 缺 encoding= {len(wide['strong'])} 处（扩面扫描）",
                        "secs": 0.0})

    bad = [r for r in results if not r["ok"]]
    if a.json:
        print(json.dumps({"schema": 1, "ok": not bad, "command": COMMAND,
                          "data": {"targets": len(results), "failed": len(bad),
                                   "results": results,
                                   "enc_wide": {"scanned": wide["scanned"],
                                                "roots": wide["roots"],
                                                "strong": wide["strong"][:20],
                                                "weak": wide["weak"][:20],
                                                "uncovered": wide["uncovered"]}}},
                         ensure_ascii=False))
        return 0 if not bad else 1

    print(f"==> {COMMAND} " + ("PASS" if not bad else f"FAIL（{len(bad)}/{len(results)} 红）"))
    if bad:
        print("  处置：`%PY% <脚本> --self-test` 单独跑，看是哪一条断言红了；"
              "红的自检说明**判据本身过期**（口径改了没跟着改）或**被测实现回退**，两者都不许放着")
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
