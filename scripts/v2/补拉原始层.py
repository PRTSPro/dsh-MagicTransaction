# -*- coding: utf-8 -*-
r"""原始层补拉 —— 凌晨无人值守任务的正本（"lake 有、原始层缺"的日子逐域回填）。

为什么是它（2026-10-13 老板指示）
====================================
> 「你要设定一个定时任务，在晚上凌晨不进行操作的时候进行补拉。」

规则：进 DuckLake 的数据必须先落原始层（源原样字节）。日更（17:30）通常会顺手落；
但**存量**（上线前的历史）与**当日失败/漏拉**需要一条独立通道回填 —— 就是本脚本。

设计要点
=========
1. **复用各域已有的补漏命令**（`原始层规则.BACKFILL`），不另写拉取逻辑 ——
   否则又多一套口径，且必然与日更漂移。
2. **每域预算上限**（`原始层规则.LIMITS`）：凌晨窗口有限，超时记「未补完」留给下一晚，
   **不无限等**（与加密域 `--budget` 同思路）。
3. **公告存量永久排除**（老板明确）：`NEVER_BACKFILL` 里的域只补近期账本非 ok 的日子。
4. **失败不静默**：逐域报 rc 与"补拉后还缺几天"，收尾给总表；任一步 rc≠0 时 rc=1。
5. 位置：**03:30**（主日更 17:30 / 复核 22:00 / 研报 22:40 之后；此时各源无新数据、
   不与生产链路抢源与抢 catalog 写锁）。
6. **收尾可见性**（2026-11-09 修，观测缺陷）：域表之后再打一次**紧凑速览**（每域一行）并
   **压在输出最末**。因为编排层只把**末 12 行**写进台账（`日更机械.step_tail`），而域表后面
   还有「⏱ 没跑完 / 判读 / ✗ 真失败」数行 ⇒ 表头两行（`ann` / `crypto`）**每晚被截掉**
   （2026-11-09 03:30 台账实测；11-04/11-07/11-08 同读数）。见 `tail_digest()` 与自检 ⑫。

跑法
=====
    %PY% scripts\v2\补拉原始层.py                 # 全量补拉（按各域预算）
    %PY% scripts\v2\补拉原始层.py --only crypto,ann
    %PY% scripts\v2\补拉原始层.py --dry-run       # 只报缺口，不拉
    %PY% scripts\v2\补拉原始层.py --lookback 3    # 覆盖回看天数（调试用）
    %PY% scripts\v2\补拉原始层.py --budget-total 2700   # 凌晨窗口模式（见下）
    %PY% scripts\v2\补拉原始层.py --json
    %PY% scripts\v2\补拉原始层.py --self-test      # 判据自检（纯函数，不联网）

退出码：0 全部成功 / 1 有域真失败**或**"没跑完"（预算/超时用尽，下一晚继续）/ 2 用法错
🆕 2026-10-17（Stage 0）：`rc=-9` = "这一域这晚没跑完"（本脚本的约定），与真失败**分开**
   在收尾行报出（`判读：没跑完（…下一晚继续）`），编排层据此记 `pending/PARTIAL`；
   两类都仍返回 rc=1 —— **"没跑完"不是成功**。
🆕 2026-12-01（DEF-20261108-05，老板批）：**归档型域（`pool`）的 -9 单列成
   `archive_pending`**（带 cleared/pending 计数）—— 它的 -9 是"**滚动存量没爬完**"，
   不是"数据缺口没补上"：不进 `unfinished`、**只有它一个时整轮 rc=0**（b1 不再因此假失败）；
   编排层把"只剩 archive_pending"的步按 PASS 记（`rc_raw` 留原值，仍可审计）。
   `crypto` **维持现状**（它的 -9 仍是"没跑完" ⇒ 整轮仍 rc=1/PARTIAL）。
   `pool` 落地命令改为**分晚预算**：每晚按剩余存量的一半给时限（`pool_landing_budget`），
   2~3 晚清空；**单晚上限仍是 300s（不放大）**。

🔴 两种预算模式（2026-11-08 修；病灶见 `NIGHTLY_BUDGET_S` 的注释）
    · **不给 `--budget-total`**（手工跑）：每域用 `原始层规则.LIMITS[域].budget_s`，或被
      `--timeout` 整体覆盖 —— 与 2026-11-08 之前**逐位相同**（零回归）。
    · **给 `--budget-total N`**（凌晨 b1 用）：启用 `NIGHTLY_BUDGET_S` 每域上限表 + **全局墙钟
      上限 N 秒**（到点后剩下的域记「没跑完」，不再起新命令）。
"""
from __future__ import annotations

import json
import os
import re
import statistics
import subprocess
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(r"E:\A-data")
# 🔴 2026-10-21：**跟随启动者**（同 `日更机械.py` 的理由）。
#   工作区内解释器自 2026-10-20 17:26 起写不进 D 盘；任务改用工作区外解释器后，
#   若本脚本仍写死 venv 路径，它拉起的补拉子进程会**再次落回受限位置** ⇒ 改了任务等于没改。
#   被旧 venv 启动时 sys.executable 就是旧 venv ⇒ 行为与改动前一致（零回归风险）。
PY = sys.executable or str(ROOT / ".venv" / "Scripts" / "python.exe")
sys.path.insert(0, str(ROOT / "scripts" / "v2"))

import 原始层 as RAW            # noqa: E402
import 原始层规则 as RULES      # noqa: E402

SUBCMDS = sorted(RULES.BACKFILL)

#: 🔴 2026-10-19：**"缺 N 天"这个词对不同域含义不同** —— 这几个域的原始层 ident **不带日期**、
#: 不按日目录组织，所以"缺 N 天"= 那 N 天**没拉**（上线前 / 未接日更 / 源侧发布延迟），
#: **不等于"拉了又丢、补拉能追回"**。它们的真实缺口要看**逐数据集**的覆盖判据
#: （`原始层质检.py --only eastmoney.<ds>`）：实测四族全是"缺 0 天"。
#: 加这个集只影响**输出措辞**（给那一行加提示），不改任何判据与行为。
_NO_DAILY_PUSH = {"eastmoney"}

#: 🔴 UTF-8 兜底（2026-10-17 补，与 `日更机械.py::_force_utf8` 同款）：凌晨 03:30 的计划任务
#: **不带** `PYTHONIOENCODING`，stdout 是 cp936 ⇒ 打印 `✓/✗/⏱` 会 `UnicodeEncodeError`
#: 把"报告"变成"崩溃"（2026-10-15 实测过同族事故：排队提示撞 GBK）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")   # type: ignore[union-attr]
    except Exception:                                        # noqa: BLE001
        pass


#: 各域补拉命令的**可接受退出码**（2026-10-13 实测校正）：
#: 这些脚本的 `rc=1` 语义是"**有失败项，已记 fail，重跑自动重做**"（正常状态，不是编排错误），
#: 例如加密域在预算内跑不完全部标的。把 1 当失败会让凌晨任务每晚都假红。
#: 真正该判红的：超时(-9)、参数错(2)、内部错(3)、异常退出。
ACCEPT_RC = {d: {0, 1} for d in ("crypto", "ann", "rep", "eastmoney", "gpcw", "pool")}

#: `run_domain` 里"这一域这晚**没跑完**"的专用退出码 —— **本脚本自己的约定**，只有两处赋值：
#: ① 域总预算用尽（还没起下一条命令）；② 某条命令超过自己的上限（`TimeoutExpired`）。
#: 它**不是**"进程被杀"、也**不是**"源坏了"⇒ 语义 = 「下一晚继续」（本文件设计要点 2）。
#: 🔴 2026-10-17（Stage 0，老板批）：此前它只被当成"一种非 0 的 rc"⇒ 每晚都写
#: `✗ xxx：rc=-9` 并整轮 rc=1，编排层按“真失败”记 FAIL（实测 3/3 晚假失败）。
RC_NOT_FINISHED = -9

#: 🆕 2026-12-01（DEF-20261108-05，老板批）：**归档型域** —— 它们的 -9 不是"数据缺口
#: 没补上"，而是"**滚动存量**没爬完"（源侧一直有历史公告，永远爬得完、单晚爬不完）。
#: 这类域的超时**单列成 `archive_pending`**（带 cleared/pending 计数）：不进 `unfinished`，
#: 也不让编排层把 b1 记成失败。`crypto` **刻意不在**这里（老板：维持现状）。
#: 判据边界：只有"没有执行异常"的 -9 才可能进 archive（见 `split_bad`，真失败优先）。
ARCHIVE_PENDING_DOMAINS = frozenset({"pool"})

#: pool 落地单份耗时的**实测值**（2026-11-08：240s 落地 17~26 份 ⇒ ≈14.3s/份，含附件）。
#: 只用于**分晚预算**的档位计算，不是判据、也不改任何下载逻辑。
POOL_ARCHIVE_PER_ITEM_S = 14.3
#: 「分晚预算」的意图：每晚清掉约**一半**剩余 ⇒ 2~3 晚清空（老板 2026-12-01 批）。
POOL_ARCHIVE_HALVINGS = 2
#: 补落（第 2 条命令）的保留时限 —— 分晚预算改落地时限时**不许动它**（见 `原始层规则`）。
POOL_EMIT_KEEP_S = 90
#: 落地命令的下限 —— 它内部有"拉清单 + 规则 SQL 快照"的固定开销（冷启动实测可达 60s），
#: 给 60s 会把"只有 1 份待爬"的夜晚反复砍成 -9（归档滚动⇒每晚重试、永远清不掉）⇒ 取 120s。
POOL_LANDING_MIN_S = 120


def _pool_target_since() -> str | None:
    """从落地脚本读 `TARGET_SINCE` —— **单一真相**，本文件不重复硬编码。

    读不到（文件没了/格式变了）⇒ `None`，调用方把计数记 `None`（**不编数字**）。
    """
    src = ROOT / "scripts" / "v2" / "落地" / "中证调样公告落地.py"
    try:
        m = re.search(r'^TARGET_SINCE\s*=\s*"([^"]+)"', src.read_text(encoding="utf-8"), re.M)
    except OSError:
        return None
    return m.group(1) if m else None


def pool_archive_progress() -> dict | None:
    """pool 存量进度（**详情口径**，与落地脚本同源）：`target / have / pending`。

    · `target` = `公告清单.json` 里 `publishDate >= TARGET_SINCE` 的条数；
    · `have`   = `元数据/中证调样公告/详情/<id>.json` 已存在的条数（按 id 比）；
    · `pending` = target − have（>0 表示还有没爬到的）。

    ⚠️ 读不到清单 / 读不到 `TARGET_SINCE` ⇒ **None**（"未知"不是 0 —— 别把不确定写成清零）。
    """
    since = _pool_target_since()
    meta = ROOT / "元数据" / "中证调样公告"
    lst = meta / "公告清单.json"
    detail = meta / "详情"
    if not since or not lst.is_file():
        return None
    try:
        recs = json.loads(lst.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(recs, list):
        return None
    target = [r for r in recs
              if isinstance(r, dict) and str(r.get("publishDate") or "") >= since]
    have_ids = {p.stem for p in detail.glob("*.json")} if detail.is_dir() else set()
    pend = [r for r in target if str(r.get("id")) not in have_ids]
    return {"since": since, "target": len(target), "have": len(target) - len(pend),
            "pending": len(pend)}


def pool_landing_budget(pending: int | None, cap: int = 300) -> int:
    """pool 落地命令的**本晚预算**（秒）—— 纯函数，`--self-test` ⑬ 测它。

    分档口径（"分晚预算" = 每晚清一批、2~3 晚清空；**绝不放大上限**）：
      · `pending` 未知或 ≤0 ⇒ `cap`（不知道就不缩；存量已清空时落地本来就 15s 内返回）；
      · 否则 = `ceil(pending / POOL_ARCHIVE_HALVINGS)` 份 × 实测单份耗时，夹在
        `[POOL_LANDING_MIN_S(120), cap]`（120 是"拉清单+规则快照"的固定开销下限）。

    ⚠️ 返回值必须满足 `本值 + POOL_EMIT_KEEP_S ≤ 400`（域预算；cap=300 时天然成立，自检钉死）。
    """
    cap = int(cap)
    if pending is None or pending <= 0:
        return cap
    need = -(-int(pending) // POOL_ARCHIVE_HALVINGS) * POOL_ARCHIVE_PER_ITEM_S
    return int(max(POOL_LANDING_MIN_S, min(cap, need)))


def archive_counts(before: dict | None, after: dict | None) -> dict:
    """把"跑前/跑后"的 pool 进度折成 `{cleared, pending, target, have}`（纯函数）。

    · `cleared` = 前 `pending` − 后 `pending`（夹 0；某一侧未知 ⇒ `None`，**不编 0**）；
    · 其余取"跑后"的值；跑后未知 ⇒ `None`。
    """
    cleared = None
    if before and after and before.get("pending") is not None and after.get("pending") is not None:
        cleared = max(0, int(before["pending"]) - int(after["pending"]))
    return {"cleared": cleared,
            "pending": (after or {}).get("pending"),
            "target": (after or {}).get("target"),
            "have": (after or {}).get("have")}

#: 一域最少值得起的秒数 —— 低于它就**不起了**（记「本轮总预算用尽」而不是给它 5 秒硬跑）。
MIN_DOMAIN_S = 60

#: 🔴 **凌晨 b1 窗口的每域预算上限（秒）** —— 仅在给了 `--budget-total` 时生效（2026-11-08 加）。
#:
#: 为什么需要它（**根因，实测**）：`日更机械.py` 的 b1 从 2026-10-15 起传 `--timeout 400`
#:   （= 每域 400s，因为 8 域 × 400 = 3200s < 编排器步超时 3600s）。这个"一刀切 400s"对三个域
#:   **结构上必然 -9**，连续 24 晚（2026-10-16~11-08 台账 rc 全 1 / FAIL）：
#:   · `ann`：窗口 7 天（`--起 today-7 --止 today`）**每晚把整窗重抓一遍**（`公告日更.py` 的
#:     窗口模式**没有**"已 ok 就跳过"，实测 11-08 03:31~03:37 把 11-01~11-05 重抓了一遍）。
#:     窗口页数实测 **160 页**（11-01~11-06）× **2.58 s/页 = 413s > 400s** ⇒ 每晚死在窗口中途，
#:     且**总是从最老的一天开始** ⇒ 最新的 2~3 天**永远走不到**。
#:     代价（2026-11-08 实测）：`daily-ingest` 的 cron 是 **`0 17 * * 1-5`**（只在周一~周五排槽，
#:     周六/周日**没有到期槽位、是设计**，见 `apps\dsh_data_daily\tasks.json`）⇒ **周末公告照发**
#:     （2026-11-07 周六实测 **1095 条**）但要等下周一 17:00 的 ingest 才入库
#:     （实测 10-24 六→10-26 一 17:43、10-31 六→11-02 一 17:24，延迟 ~2.4 天）。
#:     **b1 这个日历窗口是唯一能缩短它的通道**：`--补漏` 兜不住（它只挑账本 `partial/fail` 的行，
#:     **"整日无记录"的日子一行都没有**），RW-1 也看不见（它的 `want_days` 来自**湖内已有日子**）
#:     ⇒ 400s 让这个通道**从未缩短过**（11-07 那次拖到本文件修好后的手工补跑才入库，~1.4 天）。
#:     ⚠️ **别读成"调度器漏跑"** —— 归因与定级见 `工作区\缺陷单\20261108-06\缺陷单.md`
#:     （初版曾错判为"11-07 17:00 整轮没跑"，2026-11-08 由幕僚复核后更正）。
#:   · `crypto`：三条命令的 `timeout_s` = 950+1300+1000 = **3250s**，被 400s 覆盖 ⇒ 第 1 条被砍在
#:     400s、第 2/3 条直接「域总预算用尽」⇒ **后两条从来没跑过**；且 `--force-days` 被本文件
#:     设成"最近 30 天全量强制"（≈30 日 × 523 标的 × 3 数据集 = **47,070 单元**，实测 ~0.69 s/请求
#:     ⇒ 需 ~32,000s/轮）⇒ **物理上永远做不完**（本轮实测缺口 0，纯空转）。
#:   · `pool`：第 1 条（落地）`timeout_s=300` **每晚吃满**（源侧存量 ~2200 条、本地 655 条 ⇒
#:     剩 ~1545 条 × 14.3 s/份 ≈ 6.1 小时/晚才追得上）⇒ 该域永远 -9；第 2 条（补落）正常跑完
#:     且把 RW-5 维持在绿 ⇒ **缺口 0**。
#:
#: 本表怎么来的（**不是拍的**）：每域取"实测耗时 × 余量"，而不是统一 400：
#:   · `ann` 900：窗口 = `--起 today-7 --止 today` = **8 个日历日**，实测 11-08 那轮
#:     7 天/约 200 页用掉 699s（≈3.5s/页，含新抓日的 md 生成）⇒ 8 天窗口在"有缺口要补"的
#:     夜里需要 ~700s、稳态（全 ok、md 已有）约 530s ⇒ 给 900s 才**稳定跑完整窗**。
#:     ⚠️ 这是唯一能补"**整日无记录**"的通道（`--补漏` 只挑账本 partial/fail，无记录的日子
#:     一行都没有 ⇒ 兜不住）—— 2026-11-07 的整日缺口就是这么漏掉的（见 DEF-20261108-06）。
#:   · `pool` 400：两条 `timeout_s` 之和 300+90=390 ≤ 400 ⇒ 两条都跑得到（2026-11-05 的设计前提）。
#:   · `crypto` 400：**刻意不放大**。3250s 装不进 3600s 的步超时（还要留给另外 8 个域）⇒ 结构上
#:     不可能在本窗口跑完；放大只会挤掉别的域。它的真载体是 `cryptobatch`（08:15）的 b6/b7
#:     （`加密覆盖自愈 --max-days 7 --budget 1200` / `加密事实层自愈 --apply --max-days 3`）。
#:   · 其余 = **实测最大耗时 × ~1.3 余量**（2026-11-04~11-08 台账）：etf 231.9→300、
#:     gpcw 138.6→250、eastmoney ~228→300、index 1.2→60、rep 54.5→100。
#:     ｜`fut` 300→420（**2026-12-07 修**）：59 个在册合约 × ~5s ≈ 310s，六晚实测
#:     261.2~299.0s **每晚都贴着 300s 上限**；12-03（55/59）与 12-07（57/59）两晚被砍在
#:     299.0s ⇒ 尾部合约（V0.DCE 等）缺当日目录文件 ⇒ b2 RW-1 报
#:     「2026-12-07 fut.kline 1 个 (交易日×标识) 缺原始层文件」
#:     （台账 `机械_rawbackfill_20261207-033003.json` b1 rc=-9 / b2 RW-1）。按同一条
#:     "实测 × 1.3"口径：299 × 1.3 ≈ 389 ⇒ 取 420（≈ 40% 余量）。
#:     不按 400 一刀切，是为了让"上限之和"（3130s）贴近全局墙钟，避免"某个域吃满上限就把后面的
#:     域饿死"（那正是 2026-10-15 那次 rc=124 的同族形态）；最坏耗时 =
#:     min(3130, 2900 + 400) = 3130s < b1 步超时 3600s（`--self-test` ⑨ 现场校验）。
#:
#: ⚠️ **这张表不改任何判据**：`原始层质检` 的 RW-1~RW-5、各域 ACCEPT_RC、"没跑完"的 -9 语义
#:   一个字都没动。它只决定"凌晨这一轮每个域**最多**花多久"。
#: ⚠️ `--timeout` 仍然优先于本表（单域调试用），`原始层规则.LIMITS` 仍是手工跑的缺省值。
NIGHTLY_BUDGET_S: dict[str, int] = {
    "ann": 900,
    "pool": 400,
    "crypto": 400,
    "eastmoney": 300,
    "etf": 300,
    "fut": 420,          # 300→420（2026-12-07）：59 合约 × ~5s ≈ 310s，300s 晚晚贴顶被砍；见上方口径
    "gpcw": 250,
    "index": 60,
    "rep": 100,
}


def pick_budget(domain: str, lim: dict, timeout_s: int, nightly: bool,
                total_left: int | None) -> int:
    """算这一域本轮的预算（秒）—— 纯函数，`--self-test` ⑧ 测它。

    优先级（从高到低）：
      ① `--timeout N`（显式、单域调试）；
      ② 凌晨模式（`nightly=True`，即给了 `--budget-total`）⇒ `NIGHTLY_BUDGET_S`；
      ③ `原始层规则.LIMITS[域].budget_s`（手工跑的缺省，与旧版一致）；
    然后被"全局剩余预算" `total_left` 夹住，并抬到 `MIN_DOMAIN_S` 以上。

    ⚠️ `nightly=False` 时**完全不看** `NIGHTLY_BUDGET_S` ⇒ 手工跑的行为与 2026-11-08 之前逐位相同。
    """
    if timeout_s:
        cap = int(timeout_s)
    elif nightly:
        cap = int(NIGHTLY_BUDGET_S.get(domain) or lim.get("budget_s", 600))
    else:
        cap = int(lim.get("budget_s", 600))
    if total_left is not None:
        cap = min(cap, int(total_left))
    return max(MIN_DOMAIN_S, cap)


# ─────────────────────────────────────────────────────────────────────────────
# 加密「份数骤降日」判定（2026-11-08，老板批 A 案 / DEF-20261108-05）
#
# 背景：旧口径 `force_days = days_back(30)` 是**盲扫最近 30 天全量**
#       （30 日 × 523 标的 × 3 数据集 ≈ 47,070 单元 ≈ 32,000s/轮），而 b1 只给该域 400s
#       ⇒ 每晚做 ~1.2%、永远 -9，而实测缺口为 0（纯空转）。老板批的 A 案 = 只点名"真有洞"的天。
#
# 判据（**上线日钳制 + 稳态基线**，不是"邻日中位数"也不是"全窗口中位数"—— 两者实测都会误报）：
#   · **候选窗** = 最近 `SHORT_DAY_JUDGE_DAYS`(30，= `LIMITS["crypto"]["lookback_days"]`) 个
#     **完整日**（排除今天），再钳到**原始层上线日之后**（`原始层规则.INIT_HINT["crypto"]`）；
#   · **基线** = 最近 `SHORT_DAY_BASE_DAYS`(14) 个完整日里**有文件**的日子的份数中位数；
#   · `count(D) == 0` 或 `count(D) < SHORT_DAY_RATIO × 基线` ⇒ 点名。
#
# 🔴 为什么不能拿"全窗口中位数"当基线（**实测数据**，2026-11-08 现场）：近 30 天逐日 gz 份数是
#   **双峰漂移**的 —— 10-10~10-12 = 4,721/4,790/6,001（上线初期档位与数据集还没接全）、
#   10-19~10-29 有 12,058~16,151（回补/归档请求把那几天撑高）、11 月起稳定 7,834。
#   全窗口中位数 = 8,898 ⇒ 拿它当基线会把 10-10~10-12 判成"骤降"**天天点名**、每晚重拉那 3 天。
#   🔴 而**真正挡住它们的是上线日钳制**（10-10~10-12 早于 `INIT_HINT["crypto"]=2026-10-13`，
#   那时还没接原始层，"份数少"不是洞）—— 自检 ⑩e-2 用"去掉钳制 ⇒ 立刻误报"反证这一点。
# 🔴 为什么"邻日中位数"不行（自检 ⑩e-3 钉死）：陡升期里 10-11(4,790) 的邻日是
#   10-10(4,721)/10-12(6,001)/10-13(13,116) ⇒ 中位数被拉到 6,001 ⇒ 判成骤降（假红）。
#
# 阈值依据（实测）：近 7 个稳态日 7,309~7,834 ⇒ 最大向下抖动 = 7,309/7,834 = **93.3%**；
#   取 85% ⇒ 留 **8.3pp** 余量（正常天不点名）。能抓：整日无文件（0）、整块数据集缺失
#   （统计族 3×523 = 1,569 份 ≈ −20%）、大批标的没取、连续多日缺失。
#   **抓不住**：少量标的缺（那由 `import_log` 逐 (symbol,freq) + cryptobatch 的 b6 覆盖自愈兜）。
SHORT_DAY_RATIO = 0.85

#: 候选窗（最近几个完整日参与判定）—— 与 `LIMITS["crypto"]["lookback_days"]` 一致，**保留原 30 天覆盖**。
SHORT_DAY_JUDGE_DAYS = 30

#: 基线窗（最近几个完整日取中位数当基线）。14 天 = 覆盖两个周末周期，又不被"一个月前的时代"污染。
SHORT_DAY_BASE_DAYS = 14


#: 候选日最少要有这么多份才算"有文件"（0 ⇒ 整日无文件，直接点名）。
_SHORT_MIN_FILES = 1


def crypto_data_today() -> date:
    r"""crypto 的"今天" = **UTC 数据日**（= 原始层目录口径），不是本机本地日。

    为什么必须用 UTC（**实测病灶**，2026-11-09 修；P2）
    --------------------------------------------------
    · 加密域整体是 **UTC naive**：`加密日更.py` 模块 docstring 写死「加密 7×24，日频
      date = **UTC 日**，与 A 股 Asia/Shanghai 交易日正交」；原始层落点也是
      `raw\crypto\<UTC 日>\`（`加密日更.py` §原始层）。**目录名就是 UTC 日**。
    · b1（`补拉原始层.py` 的凌晨档）跑在**本地 03:30** = **UTC 前一天 19:30**。本机 UTC+8
      ⇒ 那一刻 `date.today()`（本地日）**永远比 UTC 日超前整 1 天**。
    · 于是旧默认把"**UTC 的今天**"当成了完整日：`crypto_short_days` 的参与集是 `d < t`，
      本地 `t` 比 UTC 日大 1 ⇒ **未收线的 UTC 今天被塞进判定集**（UTC 24:00 = 本地次日
      08:00 才收线，那时只有零星几份）⇒ 份数对 14 日基线判成"份数骤降" ⇒ 对**还在长的
      日子**下发 `--force-days`（纯浪费带宽，且把真洞淹进噪音里）。
    · 实测（2026-11-09 05:5x，本机 UTC+8；真实目录）：
        `today=date.today()` = 2026-11-09 ⇒ 点名 `['2026-11-08']`（该日 87 份 `.gz`，
        基线 7,834）；`today=crypto_data_today()` = 2026-11-08 ⇒ 点名 `[]`。
    · 与 A 股系各域**必须分开**：`ann`/`rep`/`eastmoney`/`index`/`etf`/`fut`/`gpcw`/`pool`
      的日界是**本地日/交易日**（Asia/Shanghai），一律**不许**改 UTC —— 那会把它们的
      窗口整体挪一天。所以本脚本只给 crypto 换日界（按域区分），不做全局 UTC 化。
    · 同一份"今天"的**另一个用途**（`run_domain` 里的补拉窗口 `{START}/{END}`）本轮
      **不动**：那是"拉哪段"（由 `加密日更.py` 自己的收线守卫 `_status_for` / landed-day
      判定兜着），不是"判谁"，改窗口属于另一件事、需单独验证（见回访单未验证项）。
    """
    return datetime.now(timezone.utc).date()


def crypto_short_days(*, today: date | None = None,
                      counts: dict[str, int] | None = None,
                      raw_root: Path | None = None,
                      ratio: float = SHORT_DAY_RATIO,
                      judge_days: int = SHORT_DAY_JUDGE_DAYS,
                      base_days: int = SHORT_DAY_BASE_DAYS,
                      since: str | None = None) -> tuple[list[str], dict]:
    """近 `judge_days` 天里**份数骤降**的日子（要 `--force-days` 点名的那批）—— 纯函数。

    `counts` 给定时**直接用它**（自检夹具用，不碰盘）；否则真去数
    `raw_root/crypto/<YYYY-MM-DD>/*.gz`。

    **不参与判定的日子**（缺一条就会天天误报或空转）：
      · **今天**（= `crypto_data_today()`，**UTC 数据日**，不是本地日）—— UTC 日未收线，
        份数天然只有几份；它的取数是 cryptobatch（08:15）的活；
        ⚠️ 这里传**本地日**就会把未收线的 UTC 今天判成"骤降"（P2，2026-11-09 实测）；
      · **原始层上线日之前** —— 那时还没接原始层，份数少不是"洞"（`原始层规则.INIT_HINT`）；
      · 判定窗之外（8~30 天前）—— A 案批准的收窄，见上面注释。

    返回 `(要重拉的日子升序, 诊断信息)`。
    """
    # 🔴 2026-11-09（P2 修）：默认"今天"必须是 **UTC 数据日** —— crypto 的原始层目录按 UTC
    #   日分（`raw\crypto\<UTC 日>\`），而 b1 在本地 03:30（= UTC 前一天 19:30）跑 ⇒
    #   本地 `date.today()` 比 UTC 日超前 1 天，会把**未收线的 UTC 今天**当完整日判成骤降。
    #   旧写法（病灶）默认取**本地** `date.today()`；`--self-test` ⑪c 钉死不许回退。
    t = today or crypto_data_today()
    since_s = since or RULES.INIT_HINT.get("crypto") or "1970-01-01"
    root = raw_root or RAW.RAW_ROOT

    def _count(day: str) -> int:
        if counts is not None:
            return int(counts.get(day, 0))
        p = Path(root) / "crypto" / day
        if not p.exists():
            return 0
        return sum(1 for _ in p.rglob("*.gz"))

    # ⚠️ 扫描窗必须取 `max(judge_days, base_days)`：只按 base_days 铺会**把候选窗压窄**
    #    （自检 ⑩e-1 实测踩到：base=14 ⇒ judged 只有 14 天，30 天窗形同虚设）。
    span = [(t - timedelta(days=i)).isoformat()
            for i in range(0, max(judge_days, base_days) + 1)]
    cnt = {d: _count(d) for d in span}
    complete = [d for d in span if d < t.isoformat() and d >= since_s]
    judged = complete[:judge_days]
    base_window = complete[:base_days]

    pool = [cnt[d] for d in base_window if cnt.get(d, 0) >= _SHORT_MIN_FILES]
    base = int(statistics.median(pool)) if pool else 0

    named: list[str] = []
    for d in judged:
        n = cnt.get(d, 0)
        if n < _SHORT_MIN_FILES:
            named.append(d)                     # 整日无文件 ⇒ 无条件点名
        elif base > 0 and n < ratio * base:
            named.append(d)                     # 相对稳态基线骤降
    diag = {
        "today": t.isoformat(),
        "since": since_s,
        "ratio": ratio,
        "judge_days": judge_days,
        "base_days": base_days,
        "judged": judged,
        "baseline_recent": base,
        "counts": {d: cnt[d] for d in span},
        "named": named,
    }
    return sorted(named), diag




def split_bad(results: list[dict]) -> tuple[list[dict], list[dict], list[dict]]:
    """把"未成功"的域分成 **(没跑完, 真失败, 归档滚动)** —— 纯函数，`--self-test` 就测它。

    判据（**从严**：宁可判真失败，也不许把真失败说成"没跑完"）：
      · 有 `error` 字段（执行异常）⇒ **真失败**；
      · `rc == RC_NOT_FINISHED` 且域 ∈ `ARCHIVE_PENDING_DOMAINS` ⇒ **归档滚动**
        （老板 2026-12-01 批：pool 的存量是滚动爬取，不是数据缺口）；
      · `rc == RC_NOT_FINISHED`（其余域，如 crypto）⇒ **没跑完**；
      · 其余 ⇒ **真失败**。

    ⚠️ 拆分 ≠ 放宽：
      · 真失败/没跑完，调用方仍返回 rc=1（没跑完 = PARTIAL，仍非 0）；
      · **只有"纯归档滚动"允许整轮 rc=0** —— 它不留数据缺口，进度用 cleared/pending 记账，
        且真失败永远优先（同一域即使有 archive 字段，rc 非 -9 也照判真失败）。
    """
    bad = [r for r in results
           if r.get("verdict") in ("bad_rc", "archive_pending") or r.get("error")]
    pending: list[dict] = []
    real: list[dict] = []
    archive: list[dict] = []
    for r in bad:
        if r.get("error"):
            real.append(r)
        elif r.get("rc") == RC_NOT_FINISHED and str(r.get("domain")) in ARCHIVE_PENDING_DOMAINS:
            archive.append(r)
        elif r.get("rc") == RC_NOT_FINISHED:
            pending.append(r)
        else:
            real.append(r)
    return pending, real, archive


def _log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def worst_rc(rc_last: int, timed_out: list[int]) -> int:
    """多条命令的 rc 汇总：**任一条超时/预算用尽 ⇒ 该域算「没跑完」（-9）**。

    🔴 为什么不能只取最后一条（2026-11-05 修，DEF-20261105-04 的同批）：
      `pool` 域从本轮起是**两条命令**（落地 → 补落）。落地那条必然吃满自己的
      `timeout_s`（公告存量爬不完），被砍后 `rc=-9`；而第 2 条补落正常返回 0 ⇒
      旧写法 `rec["rc"] = rc_last` 会把整个域记成 **ok**，"落地还有一大批没下"这条
      事实就只活在 `tail` 里（= **静默降级**，本仓最忌讳的一类）。
      `crypto` 三条命令本来就有同一个洞（中间那条超时、最后一条成功 ⇒ 报 ok）。

    判据（从严）：真失败（rc 既不是 0 也不是 -9）**优先**保留 —— 它比"没跑完"严重，
    不许被 -9 顶掉；`accept` 由调用方用自己的 `ACCEPT_RC` 判，本函数只做汇总。
    """
    if rc_last not in (0, RC_NOT_FINISHED):
        return rc_last
    return RC_NOT_FINISHED if timed_out else rc_last


#: 按"日历日/发布日"组织的域 —— 只有这些域的"缺 N 天"读数才有意义。
#: ⚠️ gpcw 按**报告期**（`20260630`）、pool 按**调样批次/季度**组织 ⇒ 拿运行日去套
#:    会得出"缺 400 天"这种误导读数（2026-10-13 dry-run 实测踩到）。对它们只报文件数。
DAY_KEYED = {"crypto", "ann", "rep", "eastmoney", "industry", "ashare_minute"}


def crypto_missing_days(con, lookback_days: int) -> list[str]:
    """加密：**账本完全无记录**的交易日（lake 有 K 线、`import_log` 该日零行）。

    ⚠️ **这条检测只覆盖"整日无据"，覆盖不了"账本缺某个标的的行"**（2026-10-13 实测）：
    实测 ZECUSDT/ALGOUSDT 的 1m 在 10-05~10-07 零记录，而账本那几天**有别的标的**的行
    ⇒ 本函数返回空。真正兜住那类缺口的是 `run_domain` 里的 **`--force-days` 强制重拉**
    （幂等，代价只是带宽）。本函数保留作**日级**粗判与诊断用（`--json` 里会报）。
    """
    try:
        import duckdb
        sys.path.insert(0, str(ROOT / "scripts" / "v2"))
        from lakedb import lake_attach
        alias = lake_attach(con, "crypto", ro=True, use=False)
        since = (date.today() - timedelta(days=lookback_days)).isoformat()
        have = {str(r[0]) for r in con.execute(
            f"select distinct CAST(ts AS DATE) d from {alias}.kline "
            f"where freq = '1d' and ts >= DATE '{since}'").fetchall()}
        logged = {str(r[0]) for r in con.execute(
            f"select distinct trade_date from {alias}.import_log "
            f"where dataset = 'kline' and trade_date >= DATE '{since}'").fetchall()}
        return sorted(have - logged)
    except Exception as e:  # noqa: BLE001
        print(f"  ⚠️ 算加密缺失日失败（{type(e).__name__}: {e}）")
        return []


def days_back(n: int, end: date | None = None) -> list[str]:
    e = end or date.today()
    return [(e - timedelta(days=i)).isoformat() for i in range(n)]


def raw_file_count(domain: str) -> tuple[int, int]:
    """该域原始层的 (文件数, gz 字节数) —— 对**任何**域都成立的口径。"""
    n = b = 0
    for _date, _ident, p in RAW.iter_stored(domain):
        n += 1
        try:
            b += p.stat().st_size
        except OSError:
            pass
    return n, b


def ann_complete_days(start: date, end: date) -> tuple[list[str], list[str]]:
    """公告域：窗口内**已完整落盘**与不完整/缺失的日子（DEF-20261130-01）。

    "完整" = `partial=false` ∧ 片数 > 0 ∧ **落盘时刻在凌晨补拉窗口（00:00~07:59）**。

    🔴 2026-12-02 加严（本单实测，原口径只看 partial=false，会**永久跳过残缺件**）：
    17:00 的日更 ingest 落的那份 `partial=false` 也可能被源侧 `totalpages` 少算截断 ——
    实测 11-24 落盘 1,381 条 / 实际 1,544 条（少 164）、11-27 落盘 1,194 条 / 实际 1,394 条（少 200）。
    凌晨 03:30 这一轮是**完整性通道**（源侧索引那时已收敛，且能补到前一晚发布的公告），
    所以"17:xx 落的盘"必须当晚复检一次；复检落盘后 `landed_at` 变成 03:xx，之后才会被跳过。
    """
    d = RAW.RAW_ROOT / "ann"
    complete: list[str] = []
    incomplete: list[str] = []
    day = start
    while day <= end:
        iso = day.isoformat()
        meta = d / iso / f"ann_{iso}.gz.meta"
        gz = d / iso / f"ann_{iso}.gz"
        ok = False
        if meta.is_file() and gz.is_file():
            try:
                m = json.loads(meta.read_text(encoding="utf-8"))
                ok = m.get("partial") is False and int(m.get("chunks_n") or 0) > 0
                if ok:
                    stamp = str(m.get("landed_at") or "")
                    try:
                        ok = int(stamp[11:13]) < 8      # 只认凌晨补拉窗口落的盘
                    except (ValueError, IndexError):
                        ok = False
            except Exception:                                    # noqa: BLE001
                ok = False
        (complete if ok else incomplete).append(iso)
        day += timedelta(days=1)
    return complete, incomplete


def coverage_gap(domain: str, lookback_days: int) -> tuple[list[str], int]:
    """**仅对按日组织的域**有效：最近 N 天里原始层"整日无文件"的日子。

    返回 (缺的日子, 近期有文件的日子数)。对 `DAY_KEYED` 之外的域返回 ([], 0)
    —— 宁可说"这个口径不适用"，也不给一个看起来具体其实错的数。
    """
    if domain not in DAY_KEYED:
        return [], 0
    days = days_back(lookback_days)
    d = RAW.RAW_ROOT / domain
    have = set()
    if d.exists():
        have = {p.name for p in d.iterdir() if p.is_dir() and p.name != "_index"}
    missing = [x for x in days if x not in have]
    return missing, len(have & set(days))


def run_domain(domain: str, *, lookback: int | None, dry_run: bool,
               timeout_s: int, nightly: bool = False,
               total_left: int | None = None) -> dict:
    cfg = RULES.BACKFILL.get(domain)
    if not cfg:
        return {"domain": domain, "skipped": "无补拉入口（配置未登记）"}
    lim = RULES.LIMITS.get(domain, {})
    n = int(lookback or lim.get("lookback_days", 14))
    budget = pick_budget(domain, lim, timeout_s, nightly, total_left)

    miss, n_have = coverage_gap(domain, n)
    n_files0, n_bytes0 = raw_file_count(domain)
    rec: dict = {"domain": domain, "lookback_days": n,
                 "budget_s": budget,
                 "day_keyed": domain in DAY_KEYED,
                 "missing_days_before": len(miss) if domain in DAY_KEYED else None,
                 "have_days_before": n_have if domain in DAY_KEYED else None,
                 "files_before": n_files0, "gz_bytes_before": n_bytes0,
                 "note": cfg.get("note", ""),
                 "never_backfill": RULES.NEVER_BACKFILL.get(domain, "")}
    if domain in DAY_KEYED:
        # 🔴 2026-10-19 修（**实测踩到**）：这句话原先只报"缺 N 天"，而**不同域的"缺"含义不同**，
        #    读的人（包括我）会把它当成"拉了但丢了，补拉能追回" —— 对 eastmoney 就不是：
        #      · eastmoney 的 ident **不带日期**（`valuation` / `margin` / …），原始层不按日目录组织，
        #        `coverage_gap` 数的是"最近 N 天里有**几天落过文件**"；
        #      · 所以"缺 22 天"= 那 22 天**没拉**（上线前 + 未接日更 + 源侧发布延迟），
        #        不是"拉过又丢"；**逐数据集看是"缺 0 天"**（`原始层质检 --only eastmoney.<ds>` 全 ✓）。
        #    ⇒ 把口径写进那一行，避免"域级覆盖率"被当成"可补的缺口"。
        _hint = "（'缺'= 该日无原始层文件；**不等于可补**：未接日更/上线前/源侧发布延迟都算在内）" \
            if domain in _NO_DAILY_PUSH else ""
        _log(f"--- {domain}：回看 {n} 天 / 原始层覆盖 {n_have} 天 / 缺 {len(miss)} 天"
             + (f"（{miss[0]}~{miss[-1]}）" if miss else "")
             + f"｜现 {n_files0} 份文件｜本轮预算 {budget}s" + _hint)
    else:
        # 非按日域：只报文件数（日期维度对它不适用，别给误导读数）
        _log(f"--- {domain}：按批/期组织，日期维度不适用｜现 {n_files0} 份文件 / "
             f"{n_bytes0/1048576:.1f} MiB｜本轮预算 {budget}s")
    if rec["never_backfill"]:
        _log(f"    ⚠️ 该域存量不补：{rec['never_backfill']}")

    if dry_run:
        rec["dry_run"] = True
        return rec

    # 🆕 2026-12-01（DEF-20261108-05 老板批）：归档型域（pool）的"跑前存量"。
    #   用途：① 分晚预算按剩余量分档；② 收尾算 cleared=前pending−后pending。
    _arch0 = pool_archive_progress() if domain in ARCHIVE_PENDING_DOMAINS else None

    end = date.today().isoformat()
    start = (date.today() - timedelta(days=n)).isoformat()
    # 占位符：{END}/{START} 带横线（ISO），{END8}/{START8} 紧凑 8 位
    # （各脚本参数格式不同：公告 `--起/--止` 要 `YYYYMMDD`，东财 `--date` 要 `YYYY-MM-DD`）
    fmt = dict(PY=PY, DAYS=n, END=end, START=start,
               END8=end.replace("-", ""), START8=start.replace("-", ""))
    # DEF-20261130-01（2026-12-01 首版 / 2026-12-02 加严）：公告补拉**跳过已由凌晨轮落盘的日子**。
    #   2026-11-30 首版只认 `partial=false` ⇒ 实测会**永久跳过残缺件**（17:00 落的那份
    #   partial=false 但被源侧 totalpages 少算截断：11-24 少 164 条、11-27 少 200 条）；
    #   现口径 = partial=false ∧ 片数>0 ∧ landed_at 在 00~07 点（凌晨完整性通道落过盘）。
    #   17:xx 落的盘当晚必复检一次，复检后 landed_at 变 03:xx 才会被跳过。
    _ann_skip_all = False
    if domain == "ann":
        _comp, _inc = ann_complete_days(date.fromisoformat(start), date.fromisoformat(end))
        rec["ann_complete_days"] = len(_comp)
        if _comp and not _inc:
            _log(f"    ⏭ 窗口 {len(_comp)} 天均已由凌晨轮完整落盘 ⇒ 跳过重抓"
                 f"（DEF-20261130-01）")
            _ann_skip_all = True
        elif _comp and _inc:
            _log(f"    ⏭ 跳过 {len(_comp)} 个已完整落盘日；窗口收窄 "
                 f"{start}~{end} → {_inc[0]}~{_inc[-1]}")
            start, end = _inc[0], _inc[-1]
            fmt.update(END=end, START=start,
                       END8=end.replace("-", ""), START8=start.replace("-", ""))
            rec["ann_skipped_complete"] = len(_comp)
    # 加密：用 `--force-days` 强制重拉**份数骤降的那几天** —— 覆盖"**账本缺该标的的行**"这类缺口。
    #
    # 为什么需要强制（2026-10-13 实测）：加密日更按 `import_log` 判定缺口 ——
    # **账本里没有某 (symbol, freq, 日) 的行**时它认为"无缺口"直接跳过
    # ⇒ 那些格子**永远补不上**（实测 ZECUSDT/ALGOUSDT 的 1m 在 10-05~10-07 零记录，
    # 而源侧明明有 1441 根/天；而账本里那几天**有别的标的**的记录 ⇒
    # "账本无据日"级检测抓不到它，只有逐 (symbol,freq) 才准，成本太高）。
    # 强制重拉是**幂等**的（原始层按内容 sha 去重、账本重写）⇒ 代价只是带宽。
    #
    # 🔴 2026-11-08（老板批 A 案，DEF-20261108-05）：**从"盲扫最近 N 天全量"改成"只点名骤降日"**。
    #   旧口径 `force_days = days_back(n)` = 30 天 × 523 标的 × 3 数据集 ≈ **47,070 单元**
    #   （实测 ~0.69 s/请求 ⇒ ≈ 32,000s/轮），而 b1 给该域的预算只有 400s ⇒ 每晚只做 ~1.2%、
    #   永远 -9，且**实测缺口为 0**（纯空转）。
    #
    # 🔴 同日实测：**改完 force-days 后 crypto 仍 `rc=-9`**（2026-11-08 14:33 / 14:42 两次实测）
    #   —— 说明 force-days 不是这个 -9 的根因。真正的病根（已定位、**不在本脚本可修范围**）：
    #   `加密日更.py::_done_days()` 用
    #     `status='ok' AND created_at >= trade_date + INTERVAL 1 DAY AND kind=?`
    #   判"这一天是否已完成"，而账本里 `long_short` 的 6,332 行 `kind=''`、
    #   取数侧却按 `kind='global_account'/'top_account'/'top_position'` 去查 ⇒ **永远查不到**
    #   （`open_interest`/`taker_ratio` 全是 `kind=''`，同样对不上）⇒ 每晚把 507 标的当"未跑"重拉。
    #   实测：force 集为空、窗口收到 2 天（11-06~11-07）时，仍 `rc=-9 429.1s / +0 新增`
    #   —— 纯空转，且**与窗口无关**。⇒ 修法在 `加密日更.py`（写权外）或修账本，见 DEF-20261108-05。
    #   ⚠️ 本脚本因此**只改 force_days，不动窗口**（不做无依据的覆盖收窄）。
    force_days: list[str] = []
    if domain == "crypto":
        force_days, _cdiag = crypto_short_days()
        rec["crypto_force_days"] = _cdiag
        if force_days:
            _log(f"    强制重拉 {len(force_days)} 天（份数骤降："
                 f"{', '.join(force_days)}；判据 = 近 {SHORT_DAY_BASE_DAYS} 日中位数 × "
                 f"{SHORT_DAY_RATIO:.0%}）")
        else:
            _log(f"    强制重拉集合为**空**（近 {SHORT_DAY_JUDGE_DAYS} 天无份数骤降的日子；"
                 f"中位基线 {_cdiag.get('baseline_recent')} 份/日）⇒ 本轮按账本增量跑")

    # 一个域可以有多条命令（如东财七数据集 / 加密按数据集拆三条）。
    # ⚠️ 每条命令可以有**独立超时**（`timeout_s`）：否则第一条大命令吃光总预算，
    #    后面的永远轮不到（2026-10-13 实测：kline 吃光 ⇒ 统计类数据集一直没更新）。
    raw_cmds = [] if _ann_skip_all else (cfg.get("cmds") or [cfg.get("cmd") or []])
    cmds: list[list[str]] = []
    per_to: list[int] = []
    for c in raw_cmds:
        if isinstance(c, dict):
            cmd = [str(x).format(**fmt) for x in c["cmd"]]
            per_to.append(int(c.get("timeout_s") or 0))
        else:
            cmd = [str(x).format(**fmt) for x in c]
            per_to.append(0)
        # 加密：把"**账本无据**"的日子显式点名（`--force-days`）——否则那些日子
        # 因为账本里没有行而被判"无缺口"，**永远补不上**（见 crypto_missing_days 注释）。
        if domain == "crypto" and "--force-days" not in cmd and force_days:
            cmd += ["--force-days", ",".join(force_days)]
        cmds.append(cmd)
    rec["cmds"] = [" ".join(c) for c in cmds]
    # 🆕 2026-12-01（DEF-20261108-05）：pool **分晚预算** —— 每晚按剩余存量的一半给时限，
    #   2~3 晚清空；只缩不放（`pool_landing_budget` 的上限 = 该命令自己的 timeout_s）。
    #   `--timeout` 显式调试时不介入（优先级最高，见 `pick_budget` 的注释）。
    if domain in ARCHIVE_PENDING_DOMAINS and cmds and not timeout_s:
        _cap0 = int(per_to[0] or 300)
        _tier = pool_landing_budget((_arch0 or {}).get("pending"), cap=_cap0)
        if _tier < _cap0:
            _log(f"    分晚预算：存量 pending={(_arch0 or {}).get('pending', '未知')}"
                 f" ⇒ 落地上限 {_cap0}s → {_tier}s（补落仍留 {POOL_EMIT_KEEP_S}s）")
            per_to[0] = _tier
    t0 = time.time()
    rc_last = 0
    timed_out: list[int] = []
    tails: list[str] = []
    for ci, cmd in enumerate(cmds):
        if time.time() - t0 > budget:
            tails.append(f"[{ci + 1}/{len(cmds)}] 域总预算 {budget}s 用尽，剩余留给下一晚")
            rc_last = -9
            timed_out.append(ci + 1)
            break
        left_total = int(budget - (time.time() - t0))
        left = per_to[ci] or left_total          # 优先用该命令自己的超时
        left = max(30, min(left, left_total))
        try:
            p = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=left)
            rc_last = p.returncode
            tail = ((p.stdout or "") + (p.stderr or "")).strip().splitlines()[-2:]
            tails.extend(f"[{ci + 1}/{len(cmds)}] {ln}" for ln in tail)
        except subprocess.TimeoutExpired:
            rc_last = -9
            timed_out.append(ci + 1)
            tails.append(f"[{ci + 1}/{len(cmds)}] 超该命令上限 {left}s，下一晚继续")
            continue                              # 继续下一条（别因一条卡住全放弃）
    # 🔴 2026-11-05：**多命令域不许只看最后一条的 rc**（见 `worst_rc` 的 docstring）。
    rec["rc"] = worst_rc(rc_last, timed_out)
    rec["cmds_timed_out"] = timed_out
    rec["tail"] = tails[-4:]
    rec["elapsed_s"] = round(time.time() - t0, 1)
    miss2, n_have2 = coverage_gap(domain, n)
    n_files1, n_bytes1 = raw_file_count(domain)
    rec["missing_days_after"] = len(miss2) if domain in DAY_KEYED else None
    rec["have_days_after"] = n_have2 if domain in DAY_KEYED else None
    rec["files_after"] = n_files1
    rec["gz_bytes_after"] = n_bytes1
    rec["still_missing_sample"] = miss2[:5]
    rec["new_files"] = n_files1 - n_files0
    rec["rc_ok"] = rec.get("rc") in ACCEPT_RC.get(domain, {0})
    # ⚠️ 判读口径（2026-10-13 校正）：**"有没有新数据"是主判据**，rc 只作辅助。
    #    各域脚本 rc=1 = "有失败项、已记 fail、重跑自愈"，把它当失败会让任务每晚假红；
    #    反之 rc=0 但没有新增（源侧本来就没新数据）也不该算失败。
    rec["verdict"] = ("ok" if rec["rc_ok"] else "bad_rc")
    # 🆕 2026-12-01（DEF-20261108-05 老板批）：归档型域（pool）的 -9 **单列 `archive_pending`**
    #   —— 它是"滚动存量没爬完"，不是数据缺口。`rc` 仍是 -9（事实不变），只是**不归 unfinished**；
    #   收尾的 cleared/pending 从"跑前/跑后"两次快照算（未知 ⇒ None，不编 0）。
    if domain in ARCHIVE_PENDING_DOMAINS:
        _arch1 = pool_archive_progress()
        if _arch1 and int(_arch1.get("pending") or 0) > 0:
            rec["archive_progress"] = _arch1
        if rec["rc"] == RC_NOT_FINISHED:
            rec["verdict"] = "archive_pending"
            rec["archive_pending"] = archive_counts(_arch0, _arch1)
    if domain in DAY_KEYED:
        _log(f"    rc={rec['rc']} {rec['elapsed_s']}s；覆盖 {n_have} → {n_have2} 天，"
             f"仍缺 {len(miss2)} 天；文件 {n_files0} → {n_files1}（+{rec['new_files']}）")
    else:
        _log(f"    rc={rec['rc']} {rec['elapsed_s']}s；文件 {n_files0} → {n_files1}"
             f"（新增 {rec['new_files']}）")
    if rec.get("tail"):
        for ln in rec["tail"]:
            _log("      | " + ln[:160])
    return rec


def tail_digest(results: list[dict], tot_new: int) -> list[str]:
    """收尾**域速览**：**每个域一行** + 合计行 —— 纯函数（自检 ⑫ 直接验它）。

    为什么要有它（2026-11-09 观测缺陷，老板点名；**不是**判据变更）
    ------------------------------------------------------------------
    编排层落台账时只保留**末 12 行**（`日更机械.step_tail`：`TAIL_KEEP=12` 的末 12 行
    ∪ 末 3 条失败行）。本脚本的域表按 `sorted(RULES.BACKFILL)` 打印
    （`ann, crypto, eastmoney, etf, fut, gpcw, index, pool, rep`），而表**后面**还有
    「⏱ 没跑完 × N / 判读 / ✗ 真失败 × M」数行 ⇒ **表的头两行每晚被截掉**：
    · 2026-11-09 03:30 那轮 `_state\\日更\\机械_rawbackfill_20261109-033002.json` 的 12 行
      tail 里只剩 `eastmoney…rep` 七个域，`ann` / `crypto` 的 rc 只能靠"另有 2 个域没跑完"反推；
    · 同族读数在 2026-11-04 / 11-07 / 11-08 的会话记录里反复出现 —— **不是偶发**。
    ⇒ 收尾**再打一次**紧凑版，且**压在输出最末**：台账 12 行里必然包含它。

    ⚠️ 只改**可见性**：域表照旧、判读行照旧、rc / 预算 / 判据一个字没动。
    ⚠️ 块长必须 ≤ 9 行：末 12 行 = 速览 9 + 合计 1 + 判读 1 + 上一行 1 ⇒ 判读（尤其
      「判读：没跑完」，它**不匹配** `_FAIL_LINE`）才落在 tail 内。**别在这里加行**。
    """
    rows: list[str] = []
    for r in results:
        fb, fa = r.get("files_before", "-"), r.get("files_after", "-")
        nf = r.get("new_files")
        tag = str(r.get("verdict", "-"))
        if r.get("day_keyed") and r.get("missing_days_after") is not None:
            tag += f"（仍缺 {r['missing_days_after']} 天）"
        elif r.get("day_keyed") is False:
            tag += "（按批/期）"
        # 🆕 2026-12-01（DEF-20261108-05）：归档滚动带**机器可读**计数，编排层直接解析
        #   `archive_pending` + `cleared=/pending=`（别在这里改成中文括号 —— 解析口径会断）。
        _ap = r.get("archive_pending")
        if _ap:
            tag += " cleared=%s pending=%s" % (
                "-" if _ap.get("cleared") is None else _ap.get("cleared"),
                "-" if _ap.get("pending") is None else _ap.get("pending"))
        rows.append(f"[速览] {str(r.get('domain', '-')):<10}"
                    f"{str(fb) + '→' + str(fa):>13}"
                    f"{('+' + str(nf)) if isinstance(nf, int) else '-':>6}"
                    f"{(str(r.get('elapsed_s', '-')) + 's'):>9}"
                    f"{('rc=' + str(r.get('rc', '-'))):>7}  {tag}")
    rows.append(f"合计新增原始层文件：{tot_new}")
    return rows


def self_test() -> int:
    """`split_bad` 的判据自检（**不联网、不连库、不起进程**）。

    每条都对应一类真实来因；**负例是"改回旧行为必判红"的化身**（旧行为 = 把所有非 0 rc
    一律当真失败 ⇒ 每晚 3 个域假失败，实测 3/3 晚）。
    """
    ok = True
    n = 0

    def ck(name: str, cond: bool) -> None:
        nonlocal ok, n
        n += 1
        ok = ok and bool(cond)
        print(f"  {'✓' if cond else '✗'} {name}")

    def mk(dom: str, rc, **kw) -> dict:
        return {"domain": dom, "rc": rc, **kw}

    p, r, a = split_bad([mk("ann", RC_NOT_FINISHED, verdict="bad_rc"),
                         mk("pool", 0, verdict="ok")])
    ck("① 只有 -9（预算/超时用尽）⇒ 算「没跑完」、**不算真失败**",
       [x["domain"] for x in p] == ["ann"] and r == [] and a == [])
    p, r, a = split_bad([mk("ann", RC_NOT_FINISHED, verdict="bad_rc"),
                         mk("crypto", 3, verdict="bad_rc")])
    ck("② -9 与真 rc 混在一起 ⇒ 「真失败」优先，两类都仍被报出",
       [x["domain"] for x in p] == ["ann"] and [x["domain"] for x in r] == ["crypto"])
    p, r, a = split_bad([mk("crypto", RC_NOT_FINISHED, verdict="bad_rc",
                            error="FileNotFoundError: x")])
    ck("③ 带 error 的 -9（执行异常）⇒ 判真失败（不许被 -9 吞掉）",
       p == [] and [x["domain"] for x in r] == ["crypto"] and a == [])
    p, r, a = split_bad([mk("rep", 0, verdict="ok"), mk("eastmoney", 1, verdict="ok")])
    ck("④ rc=0 与可接受 rc=1 ⇒ 根本不进 bad（verdict 不是 bad_rc）",
       p == [] and r == [] and a == [])
    p, r, a = split_bad([mk("gpcw", 2, verdict="bad_rc")])
    ck("⑤ rc=2（参数错）⇒ 真失败", p == [] and [x["domain"] for x in r] == ["gpcw"])
    # ⚠️ 标记语必须落在**输出尾部**编排层才认得出 —— 这条钉死收尾行的措辞（改名字就红）
    src = Path(__file__).read_text(encoding="utf-8")
    ck("⑥ 收尾行含机器可读标记「判读：没跑完」（编排层 `PENDING_MARKERS` 认它）",
       "判读：没跑完" in src and "RC_NOT_FINISHED = -9" in src)
    # ⑦ 多命令域的 rc 汇总（2026-11-05 加）：**任一条超时 ⇒ 整域「没跑完」**。
    #    负例化身：把 `worst_rc` 改回"只取最后一条 rc" ⇒ ⑦a/⑦b 立刻红
    #    （pool 域落地超时 + 补落成功 = 报 ok 的那次静默降级）。
    ck("⑦a 末条成功但前一条超时 ⇒ 仍判「没跑完」（不许被最后一条的 0 抹掉）",
       worst_rc(0, [1]) == RC_NOT_FINISHED)
    ck("⑦b 末条真失败（rc=2）+ 有超时 ⇒ 真失败优先，不被 -9 顶掉",
       worst_rc(2, [1]) == 2)
    ck("⑦c 无超时 ⇒ 沿用末条 rc（0 仍 ok / 1 仍按域 ACCEPT_RC 判）",
       worst_rc(0, []) == 0 and worst_rc(1, []) == 1)
    # ⑧ 每域预算分配（2026-11-08 加）：**负例化身 = 改回"一刀切 400s"**（⑧b/⑧c 立刻红）。
    #    实测病灶：`ann` 的 7 天窗口实测需 413s > 400s ⇒ 每晚死在窗口中途、最新几天永远走不到
    #    （2026-11-07 的整日缺口就是这么漏的，见 `NIGHTLY_BUDGET_S` 注释）。
    _lim_ann = {"budget_s": 3600}
    _lim_pool = {"budget_s": 400}
    ck("⑧a 手工跑（nightly=False）⇒ 用 LIMITS，与 2026-11-08 之前逐位相同（ann 仍 3600）",
       pick_budget("ann", _lim_ann, 0, False, None) == 3600
       and pick_budget("pool", _lim_pool, 0, False, None) == 400)
    ck("⑧b 凌晨模式 ⇒ ann 拿到 900s（> 实测 8 天窗口需求 ~700s），不再是一刀切 400",
       pick_budget("ann", _lim_ann, 0, True, None) == NIGHTLY_BUDGET_S["ann"] == 900
       and NIGHTLY_BUDGET_S["ann"] > 700)
    ck("⑧c `--timeout` 显式优先于凌晨表（单域调试仍可钉死 400）",
       pick_budget("ann", _lim_ann, 400, True, None) == 400)
    ck("⑧d 全局剩余不足 ⇒ 被夹住（不会超出本轮墙钟），但仍有下限 60s",
       pick_budget("ann", _lim_ann, 0, True, 120) == 120
       and pick_budget("ann", _lim_ann, 0, True, 5) == MIN_DOMAIN_S)
    ck("⑧e 未登记的域在凌晨模式回落到 LIMITS，不会变成 0 秒",
       pick_budget("brand_new", {"budget_s": 900}, 0, True, None) == 900)
    # ⑨ 凌晨模式最坏耗时必须 < 编排器步超时（3600s）—— 这条钉死"别把窗口撑爆"。
    #    实测约束：`日更机械` b1 步超时 3600s、03:30 起跑 ⇒ 04:30 硬墙（之后 08:15 是 crypto-batch）。
    #    最坏耗时 = min(① 各域上限之和, ② 全局墙钟 + 排在后面那些域里最大的上限)
    #      —— ① 是"每域都吃满"的上界；② 是"全局墙钟到点、但已起跑的那个域还会再跑满自己上限"。
    #    🔴 ② 里的全局墙钟**从 `日更机械.py` 的 b1 argv 现场读**（不是抄一个常数）：
    #      谁改了 b1 的参数而没同步这张表，这条当场红。
    _b1_src = (ROOT / "scripts" / "v2" / "日更机械.py").read_text(encoding="utf-8")
    _m_bt = re.search(r"--budget-total\",\s*\"(\d+)\"", _b1_src)
    _bt = int(_m_bt.group(1)) if _m_bt else 0
    _sum_caps = sum(NIGHTLY_BUDGET_S.values())
    _first = SUBCMDS[0] if SUBCMDS else ""
    _late_max = max(v for d, v in NIGHTLY_BUDGET_S.items() if d != _first)
    _worst = min(_sum_caps, _bt + _late_max)
    ck(f"⑨ b1 的 --budget-total={_bt}（现场读自 日更机械.py）+ 每域上限之和 {_sum_caps} "
       f"⇒ 最坏 {_worst}s < 步超时 3600s（03:30 起跑 ⇒ 不越过 04:30 硬墙）",
       _bt > 0 and _worst < 3600)
    # ⑩ 加密「份数骤降日」判定（2026-11-08，老板批 A 案 / DEF-20261108-05）。
    #    负例化身 = **改回 `force_days = days_back(30)`**（⑩b/⑩e-1 立刻红：
    #    盲扫会把"没洞的日子"也点名，那正是这轮要修的病）。
    #    ⚠️ 夹具必须**铺满整个候选窗**（默认 30 天）：缺的日子会被当成"整日无文件"而点名 ——
    #       这正是 ⑩d 的判据，别让别的用例被它污染。
    _T = date(2026, 11, 8)                       # 今天（周日，不参与判定）

    def _fi(**over) -> dict:
        """铺满 10-09~11-07 全 30 天为稳态 7,834，再按用例覆盖指定日。"""
        d = {(date(2026, 11, 7) - timedelta(days=i)).isoformat(): 7834 for i in range(0, 30)}
        d["2026-11-08"] = 5                      # 今天，未收线
        for k, v in over.items():
            d[k.replace("_", "-")] = v
        return d

    _n1, _d1 = crypto_short_days(today=_T, counts=_fi(**{"2026-11-04": 700}))
    ck("⑩a 夹具「某天份数骤降（7834→700）」⇒ **必须点名那一天**（真有洞一定被点名）",
       _n1 == ["2026-11-04"])
    _J = _fi(**{"2026-11-07": 7309, "2026-11-04": 7833, "2026-11-01": 7833})
    _n2, _d2 = crypto_short_days(today=_T, counts=_J)          # 7309/7834 = 93.3%
    ck("⑩b 夹具「正常抖动（7,309 vs 7,834 = 93.3%）」⇒ **不点名**（正常天一律不点名）",
       _n2 == [])
    ck("⑩c 今天（未收线，只有 5 份）**不参与判定** ⇒ 不被点名",
       "2026-11-08" not in _n2 and _d2["today"] == "2026-11-08")
    _n3, _ = crypto_short_days(today=_T, counts=_fi(**{"2026-11-04": 0}))
    ck("⑩d 整日无文件（0 份）⇒ **无条件点名**（哪怕邻居也是 0）", _n3 == ["2026-11-04"])
    # ⑩e **时代差**（上线初期档位/数据集没接全，份数天然低）⇒ 不许点名。
    #    这一条钉死两个被实测否决的实现：① 全窗口中位数（8,898）会把 10-10~10-12 天天点名；
    #    ② **邻日中位数**在陡升期也会误报（10-11=4,790 的邻日 10-10/10-12/10-13 = 4,721/6,001/13,116
    #    ⇒ 中位数被拉到 6,001 ⇒ 判成骤降）。现口径「上线日钳制 + 近 14 日中位数基线」免疫。
    _AGE = _fi(**{"2026-10-12": 6001, "2026-10-11": 4790, "2026-10-10": 4721,
                  "2026-10-09": 4700, "2026-10-13": 13116, "2026-10-14": 8901,
                  "2026-10-15": 8889, "2026-10-16": 8898, "2026-10-17": 10848,
                  "2026-10-18": 12216})
    _n4, _d4 = crypto_short_days(today=_T, counts=_AGE)
    ck("⑩e-1 夹具「时代差（上线初期 4.7k~6.0k，之后稳态 7.8k）」+ **默认口径（30 天窗 / 14 天基线）**"
       "⇒ 不点名，基线 7,834",
       _n4 == [] and _d4["baseline_recent"] == 7834 and len(_d4["judged"]) >= 25)
    _n4b, _ = crypto_short_days(today=_T, counts=_AGE, since="1970-01-01")
    ck("⑩e-2 反证「上线日钳制」是**载重前提**：同一夹具去掉 `since` 钳制 ⇒ 10-10~10-12 立刻被点名"
       "（那就是每晚重拉 3 天、永远跑不完）",
       {"2026-10-10", "2026-10-11", "2026-10-12"} <= set(_n4b))
    # ⑩f 上线日（2026-10-13）之前的日子**一律不判**（那时还没接原始层，份数少不是洞）
    _n5, _d5 = crypto_short_days(today=_T, counts=_fi(**{"2026-10-10": 0}))
    ck("⑩f 原始层上线日（2026-10-13）之前**不判**（`INIT_HINT['crypto']`；上线前少不是洞）",
       "2026-10-10" not in _n5 and _n5 == [])
    # ⑩g **连续两日骤降**都要点名（基线法能抓，而"邻日法"会因邻居也低而漏掉）
    _n6, _ = crypto_short_days(today=_T, counts=_fi(**{"2026-11-04": 600, "2026-11-03": 600}))
    ck("⑩g 连续两日骤降（600/600）⇒ **两日都点名**（基线法能抓；邻日法会漏）",
       _n6 == ["2026-11-03", "2026-11-04"])
    # ⑪ crypto 的"今天"必须是 **UTC 数据日**（2026-11-09 修，P2 回归）。
    #    病灶：默认"今天"用**本地日**，而 b1 跑在本地 03:30（= UTC 前一天 19:30）⇒ 本地日
    #    比 UTC 日**超前 1 天** ⇒ 把**还没收线的 UTC 今天**当完整日判定 ⇒ 份数（实测 87）对
    #    基线 7,834 判成"骤降" ⇒ 对未收线的日子下发 `--force-days`。
    #    负例化身 = **把默认改回本地 `date.today()`**：⑪c 立刻红（源码断言），⑪b 是它的行为形态。
    _UTC_T = date(2026, 11, 8)                  # 本地 11-09 03:30 时的 **UTC 今天**（未收线）
    _UNCLOSED = _fi(**{"2026-11-08": 87})       # 真实份数（`raw\crypto\2026-11-08` 的 87 个 .gz）
    _n11a, _d11a = crypto_short_days(today=_UTC_T, counts=_UNCLOSED)
    ck("⑪a 传 **UTC 今天** ⇒ 未收线的当天不参与判定、不点名（修复后的行为）",
       _n11a == [] and _d11a["today"] == "2026-11-08")
    _n11b, _ = crypto_short_days(today=_UTC_T + timedelta(days=1), counts=_UNCLOSED)
    ck("⑪b 传「本地今天」（= UTC 今天 + 1）⇒ 未收线的 UTC 今天**立刻被点名**"
       "（这就是 2026-11-09 03:30 的假阳性；证明「用哪一天当今天」是载重前提）",
       _n11b == ["2026-11-08"])
    #    ⚠️ 负例针必须**拼**出来：本文件自身就是被扫对象，写成一个字面量会让这条自证为真。
    _bad_default = "t = today or " + "date.today()"
    ck("⑪c DEFAULT 必须来自 `crypto_data_today()`（UTC）；源码里不许再有「本地 date.today() 作默认」"
       "（改回本地日这条立刻红）",
       "t = today or crypto_data_today()" in src and _bad_default not in src)
    _n11d, _d11d = crypto_short_days(counts=_fi())      # 不传 today ⇒ 走默认值
    ck("⑪d 不传 `today` ⇒ 走 UTC 数据日（`crypto_data_today()`），不是本地 `date.today()`"
       "（本机 00:00~08:00 两者不同，这条在窗口内会红）",
       _d11d["today"] == crypto_data_today().isoformat()
       and crypto_data_today() == datetime.now(timezone.utc).date())

    # ⑫ 收尾「域速览」必须扛得住台账 12 行截断（2026-11-09 观测缺陷修）。
    #    负例化身 = **把速览放回判读行之前**（= 改前布局）⇒ ⑫c 立刻红（ann/crypto 被截掉）。
    #    ⚠️ 截断规则**不抄第二份**：直接调 `日更机械.step_tail`（生产用的真实截断函数，
    #       `TAIL_KEEP=12` = 台账 tail 行数）。
    import 日更机械 as _MECH
    _doms = ["ann", "crypto", "eastmoney", "etf", "fut", "gpcw", "index", "pool", "rep"]
    _res9: list[dict] = []
    for _i, _d in enumerate(_doms):
        _res9.append({"domain": _d, "files_before": 100, "files_after": 100 + _i,
                      "new_files": _i, "elapsed_s": 1.0 + _i, "rc": 0, "verdict": "ok",
                      "day_keyed": True, "missing_days_after": 0})
    _res9[0].update({"rc": RC_NOT_FINISHED, "verdict": "bad_rc"})      # ann 没跑完
    _res9[1].update({"rc": RC_NOT_FINISHED, "verdict": "bad_rc"})      # crypto 没跑完
    _res9[3].update({"rc": 1, "verdict": "bad_rc", "day_keyed": False,
                     "still_missing_sample": []})                     # etf 真失败（rc=1）
    _dig = tail_digest(_res9, 250)
    ck(f"⑫a 速览 = **每域一行** + 合计（{len(_doms)} 域 ⇒ {len(_doms) + 1} 行），"
       "每行首字段是自己的域名（编排层/人眼都靠它定位）",
       len(_dig) == len(_doms) + 1
       and all(ln.split()[1] == _d for ln, _d in zip(_dig, _doms))
       and _dig[-1].startswith("合计新增原始层文件："))
    # 台账那 12 行（混合场景 = 2 个没跑完 + 1 个真失败）：
    _verdict = [f"   ⏱ {d}：rc=-9 预算/超时用尽（下一晚继续）"
                for d in ("crypto", "pool")] + \
               ["判读：FAIL（1 个域真失败，另有 2 个域没跑完）",
                "   ✗ etf：rc=1 []"]
    _tail = _MECH.step_tail("\n".join(_verdict + _dig))
    ck("⑫b 台账 12 行 tail（真函数 `step_tail`）里 **ann 与 crypto 行都在**（改前布局会掉）",
       any(ln.startswith("[速览] ann") for ln in _tail)
       and any(ln.startswith("[速览] crypto") for ln in _tail))
    ck("⑫c 同一 tail 里判读行与真失败行也都还在（速览没把它们挤出 tail）",
       any("判读：FAIL" in ln for ln in _tail) and any("✗ etf" in ln for ln in _tail))
    # 反证：速览放回判读行**之前**（= 改前的位置）⇒ 同样的 12 行装不下 ann/crypto
    _tail_old = _MECH.step_tail("\n".join(_dig + _verdict))
    ck("⑫d 反证：速览放在判读行**之前** ⇒ ann/crypto 被截掉"
       "（= 2026-11-09 台账实测到的缺陷形态，证明「压在最后」是载重前提）",
       not any("[速览] ann" in ln for ln in _tail_old)
       and not any("[速览] crypto" in ln for ln in _tail_old))
    # 纯 pending 场景（没有 ✗ 行）：靠"判读：FAIL"这条失败特征救不了「判读：没跑完」，
    # 它只能靠"块长 ≤ 9 行"落进 tail ⇒ 这条钉死块长上限，谁给速览加行就红。
    _tail_pend = _MECH.step_tail("\n".join(
        _verdict[:2] + ["判读：没跑完（2 个域预算/超时用尽，下一晚继续）—— 不是失败，别按失败排查"]
        + _dig))
    ck("⑫e 纯 pending 场景（无 ✗ 行）下「判读：没跑完」**也落在 12 行 tail 内**"
       "（它不匹配 `_FAIL_LINE`，只能靠速览块长 ≤9 保证 ⇒ 这条钉死块长上限）",
       any("判读：没跑完" in ln for ln in _tail_pend)
       and any(ln.startswith("[速览] ann") for ln in _tail_pend))

    # ⑬ 归档型域（pool）单列（🆕 2026-12-01，DEF-20261108-05 老板批）。
    #    负例化身：把 `ARCHIVE_PENDING_DOMAINS` 清空 ⇒ ⑬a 红（pool 又回 unfinished）；
    #    把 pool 加进 crypto 的判定（不看域）⇒ ⑬b 红（crypto 被顺带洗白）。
    p, r, a = split_bad([mk("pool", RC_NOT_FINISHED, verdict="archive_pending")])
    ck("⑬a pool 的 -9 ⇒ 归「归档滚动」，**不进**没跑完/真失败（b1 不因此失败）",
       p == [] and r == [] and [x["domain"] for x in a] == ["pool"])
    p, r, a = split_bad([mk("crypto", RC_NOT_FINISHED, verdict="bad_rc"),
                         mk("pool", RC_NOT_FINISHED, verdict="bad_rc")])
    ck("⑬b crypto 的 -9 仍是「没跑完」（老板：crypto 维持现状，不许被 pool 顺带洗白）",
       [x["domain"] for x in p] == ["crypto"] and [x["domain"] for x in a] == ["pool"])
    p, r, a = split_bad([mk("pool", 2, verdict="bad_rc")])
    ck("⑬c pool 的真失败（rc=2）不被 archive 规则吞掉",
       p == [] and a == [] and [x["domain"] for x in r] == ["pool"])
    p, r, a = split_bad([mk("pool", RC_NOT_FINISHED, verdict="archive_pending",
                            error="TimeoutError: boom")])
    ck("⑬d 带 error 的 pool -9（执行异常）仍判真失败（真失败优先）",
       a == [] and [x["domain"] for x in r] == ["pool"])
    ck("⑬e 分晚预算：未知/0 ⇒ 上限 300；1 份 ⇒ 下限 120s；40 份 ⇒ 286s；270 份 ⇒ 300s；且 +90 ≤ 400",
       (pool_landing_budget(None) == 300 and pool_landing_budget(0) == 300
        and pool_landing_budget(1) == 120
        and pool_landing_budget(40) == 286 and pool_landing_budget(270) == 300
        and all(pool_landing_budget(n) + POOL_EMIT_KEEP_S <= 400
                for n in (None, 0, 1, 10, 40, 135, 270, 1000))))
    _ac = archive_counts({"pending": 30}, {"pending": 18, "target": 40, "have": 22})
    ck("⑬f archive 计数：cleared=前pending−后pending（夹 0）；未知 ⇒ None（不编 0）",
       (_ac == {"cleared": 12, "pending": 18, "target": 40, "have": 22}
        and archive_counts({"pending": 5}, {"pending": 9})["cleared"] == 0
        and archive_counts(None, {"pending": 3})["cleared"] is None
        and archive_counts({"pending": 3}, None)["pending"] is None))
    ck("⑬g 速览行带机器可读标记 `archive_pending cleared=… pending=…`（编排层靠它解析）",
       "archive_pending" in src and " cleared=%s pending=%s" in src)

    print(f"\n判据自检 {'全部通过' if ok else '有失败'}（{n} 例）")
    return 0 if ok else 1


def main(argv: list[str]) -> int:
    if "--self-test" in argv:
        return self_test()
    dry = "--dry-run" in argv
    as_json = "--json" in argv
    lookback = None
    only = list(SUBCMDS)
    timeout_s = 0
    budget_total = 0
    i = 0
    while i < len(argv):
        x = argv[i]
        if x == "--lookback" and i + 1 < len(argv):
            lookback = int(argv[i + 1]); i += 1
        elif x == "--only" and i + 1 < len(argv):
            only = [s.strip() for s in argv[i + 1].split(",") if s.strip()]; i += 1
        elif x == "--timeout" and i + 1 < len(argv):
            timeout_s = int(argv[i + 1]); i += 1
        elif x == "--budget-total" and i + 1 < len(argv):
            budget_total = int(argv[i + 1]); i += 1
        i += 1
    bad = [d for d in only if d not in RULES.BACKFILL]
    if bad:
        print(f"bad_args: 未知域 {bad}（可用：{'/'.join(SUBCMDS)}）")
        return 2
    if budget_total < 0:
        print("bad_args: --budget-total 必须是正整数秒")
        return 2

    nightly = budget_total > 0
    _log(f"原始层补拉：{len(only)} 个域"
         + ("（dry-run）" if dry else "")
         + f"｜根 {RAW.RAW_ROOT}｜开关 {'on' if RAW.stats()['enabled'] else 'off'}"
         + (f"｜凌晨模式：全局 {budget_total}s + 每域上限 {NIGHTLY_BUDGET_S}" if nightly else ""))
    if not RAW.stats()["enabled"]:
        _log("⚠️ 原始层落盘开关是关的（ADATA_RAW_LAYER=0）—— 补拉不会产生原始层文件")

    # 🔴 全局墙钟上限（`--budget-total`）：每域预算 = min(本域上限, 全局剩余)。
    #    到点后**剩下的域不再起命令**，逐个记 rc=-9「本轮总预算用尽」—— 与"域内没跑完"同一个
    #    语义桶（`split_bad` 归 pending），**不吞成 ok**：它们没跑，就得看得见。
    t_run = time.time()
    results = []
    for d in only:
        total_left = None
        if nightly:
            total_left = int(budget_total - (time.time() - t_run))
            if total_left < MIN_DOMAIN_S:
                _log(f"--- {d}：跳过 —— 本轮全局预算 {budget_total}s 已用尽"
                     f"（剩 {max(0, total_left)}s < 最少 {MIN_DOMAIN_S}s）")
                results.append({"domain": d, "rc": RC_NOT_FINISHED, "verdict": "bad_rc",
                                "budget_s": 0,
                                "tail": [f"本轮全局预算 {budget_total}s 用尽，本域未起命令"
                                         f"（下一晚继续）"]})
                continue
        try:
            results.append(run_domain(d, lookback=lookback, dry_run=dry,
                                      timeout_s=timeout_s, nightly=nightly,
                                      total_left=total_left))
        except Exception as e:  # noqa: BLE001
            _log(f"    ✗ {d} 执行异常：{type(e).__name__}: {e}")
            results.append({"domain": d, "rc": -1, "error": f"{type(e).__name__}: {e}"})

    bad_rc = [r for r in results
              if r.get("verdict") in ("bad_rc", "archive_pending") or r.get("error")]
    ok_n = len(results) - len(bad_rc)
    pending_domains, real_bad, archive_domains = split_bad(results)

    if as_json:
        code = ("backfill_failed" if real_bad
                else ("budget_exhausted" if pending_domains else ""))
        err = None
        if real_bad or pending_domains:
            if real_bad:
                msg = f"{len(real_bad)} 个域真失败"
                if pending_domains:
                    msg += f"，另有 {len(pending_domains)} 个域没跑完（下一晚继续）"
            else:
                msg = f"{len(pending_domains)} 个域没跑完（预算/超时用尽，下一晚继续；非失败）"
            if archive_domains:
                msg += f"；另有 {len(archive_domains)} 个归档域滚动中（archive_pending，非失败）"
            err = {"code": code, "message": msg}
        print(json.dumps({"schema": 1, "ok": not real_bad and not pending_domains,
                          "data": {"results": results, "dry_run": dry,
                                   "pending_domains": [r["domain"] for r in pending_domains],
                                   "failed_domains": [r["domain"] for r in real_bad],
                                   # 🆕 2026-12-01（DEF-20261108-05）：归档滚动单列，带 counts。
                                   "archive_pending": [r["domain"] for r in archive_domains],
                                   "archive_progress": {r["domain"]: r.get("archive_pending")
                                                        for r in archive_domains}},
                          "error": err}, ensure_ascii=False, default=str))
        return 1 if (real_bad or pending_domains) else 0

    print()
    print("域            文件(前→后)   新增   耗时      rc  判读")
    tot_new = 0
    for r in results:
        fb, fa = r.get("files_before", "-"), r.get("files_after", "-")
        nf = r.get("new_files")
        if isinstance(nf, int):
            tot_new += nf
        verdict = r.get("verdict", "-")
        if r.get("day_keyed") and r.get("missing_days_after") is not None:
            verdict += f"（仍缺 {r['missing_days_after']} 天）"
        elif r.get("day_keyed") is False:
            verdict += "（按批/期）"
        print(f"{r['domain']:<13}{str(fb) + '→' + str(fa):>14}"
              f"{str(nf if nf is not None else '-'):>7}"
              f"{(str(r.get('elapsed_s', '-')) + 's'):>10}"
              f"{str(r.get('rc', '-')):>5}  {verdict}")
    print()
    # 🔴 2026-11-09（观测缺陷修）：收尾**再打一次**紧凑域速览，且**压在输出最末**。
    #    病灶见 `tail_digest()` 的 docstring（台账 tail 只留末 12 行 ⇒ `ann`/`crypto` 每晚被截掉）。
    #    ⚠️ 只改**可见性**：域表、判读行、rc、预算、判据一个字没动。
    def _emit_digest() -> None:
        for _ln in tail_digest(results, tot_new):
            print(_ln)

    def _emit_archive() -> None:
        """🆕 2026-12-01（DEF-20261108-05）：归档滚动域单列一行（与"没跑完"分开说）。"""
        for r in archive_domains:
            _ap = r.get("archive_pending") or {}
            print(f"   📦 {r['domain']}：archive_pending（本轮清 {_ap.get('cleared', '-')} / "
                  f"仍剩 {_ap.get('pending', '-')}；rc={r.get('rc')} = 存量没爬完，不是失败）")

    # 🆕 纯归档滚动 ⇒ **整轮 PASS**（老板 2026-12-01 批）：它不留数据缺口，进度按
    #   cleared/pending 记账；真失败/没跑完的优先级仍在上面的分支（先判它们）。
    if not real_bad and not pending_domains and archive_domains:
        _emit_archive()
        print(f"判读：PASS（archive 滚动：{len(archive_domains)} 个归档域存量未清空，"
              f"下一晚继续；不是失败，别按失败排查）")
        _emit_digest()
        return 0

    if real_bad:
        for r in pending_domains:              # 两类都要报，但不混在一个桶里
            print(f"   ⏱ {r['domain']}：rc={r.get('rc')} 预算/超时用尽（下一晚继续）")
        print(f"判读：FAIL（{len(real_bad)} 个域真失败"
              + (f"，另有 {len(pending_domains)} 个域没跑完" if pending_domains else "")
              + (f"，{len(archive_domains)} 个归档域滚动中" if archive_domains else "") + "）")
        for r in real_bad:
            print(f"   ✗ {r['domain']}：rc={r.get('rc')} "
                  f"{r.get('error') or r.get('still_missing_sample')}")
        _emit_archive()
        _emit_digest()
        return 1
    if pending_domains:
        for r in pending_domains:
            print(f"   ⏱ {r['domain']}：rc={r.get('rc')} 预算/超时用尽（下一晚继续）")
        # 🔴 收尾行**必须落在台账 tail 内**：编排层只取输出尾部做判读（`日更机械._step_tail` /
        #    `classify_pending` 的标记表）。`tail_digest()` 的块长 ≤9 行保证了这一点
        #    （末 12 行 = 速览 9 + 合计 1 + 判读 1 + 前一行 1）。
        print(f"判读：没跑完（{len(pending_domains)} 个域预算/超时用尽，下一晚继续）"
              f"—— 不是失败，别按失败排查")
        _emit_archive()
        _emit_digest()
        return 1      # ⚠️ 仍是 1：「没跑完」**不是成功**（编排层记 PARTIAL、rc 仍非 0）
    # ---------------------------------------------------------------- 收尾：补完原料 ⇒ 重算派生
    # 🔴 2026-10-19 新增（**当天实测踩到**）：补拉会把**新正文/新数据**带进来，而派生表
    #    （`rep_daily_stats` / `rep_stock_daily` / `rep_org_daily` / `rep_eps_revision` / `rep_theme_daily`）
    #    是**上一次汇总时**算出来的 ⇒ 补完不重算，`研报质检` 的 **R5「派生 vs 重算」会一直红**。
    #    实测：补回 3 篇正文 + 清掉 1 条孤儿索引后，R1/R2 立刻转绿，**R5 仍红**，直到
    #    手跑一次 `研报汇总.py` 才绿。**"补数据"与"重算派生"必须成对**，否则每晚补拉都会
    #    制造一个新的假红（并按 `.agents\docs\已知陷阱.md` 的教训训练人忽略告警）。
    #    只对**本次真跑过的域**重算（`--dry-run` / 没跑到的域不碰），且失败只告警不改 rc
    #    （重算是**派生**，原料已在盘上，下一晚还能再来一次）。
    _RECOMPUTE = {"rep": ([PY, str(ROOT / "scripts" / "v2" / "落地" / "研报汇总.py")],
                          "研报汇总（R5 派生 vs 重算）")}
    touched = [r["domain"] for r in results if not r.get("dry") and r.get("rc") in (0, 1)]
    for _dom in touched:
        _job = _RECOMPUTE.get(_dom)
        if not _job:
            continue
        _argv, _why = _job
        try:
            _p = subprocess.run(_argv, cwd=str(ROOT), capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=600)
            _ok = _p.returncode == 0
            print(f"   派生重算（{_why}）：{'OK' if _ok else 'FAIL rc=%d' % _p.returncode}")
            if not _ok:
                print(f"      ⚠️ 派生表可能仍过期 ⇒ 质量检定会报 R5；重算失败不改 rc（原料已在盘上）")
        except Exception as _e:                                  # noqa: BLE001
            print(f"   派生重算（{_why}）：异常 {type(_e).__name__}: {_e}（不改 rc）")
    print(f"判读：PASS（{ok_n} 个域跑完；rc=1 表示该域「有失败项已记 fail、重跑自愈」，"
          f"不算编排失败）")
    _emit_digest()
    return 0


if __name__ == "__main__":
    # ── CLI 守卫（.agents\docs\CLI接口规范.md §6；门禁「CLI 契约」域 F2/F6）──────────
    # -h/--help 打用法退 0；未知旗标 bad_args 退 2；取值旗标缺值 bad_args。
    # `_cli` 导入即做 stdout/stderr 编码兜底（GBK 管道下打 ⇒/✓ 不再崩，已知陷阱 14）。
    _KNOWN_FLAGS = ('--self-test', '--dry-run', '--json', '--lookback', '--only', '--timeout',
                    '--budget-total')
    _VALUE_FLAGS = ('--lookback', '--only', '--timeout', '--budget-total')
    import os as _os_q, sys as _sys_q
    _here_q = _os_q.path.dirname(_os_q.path.abspath(__file__))
    for _d_q in (_here_q, _os_q.path.dirname(_here_q)):
        if _d_q not in _sys_q.path:
            _sys_q.path.insert(0, _d_q)
    from _cli import guard_argv as _guard_q
    _guard_q(_KNOWN_FLAGS, __doc__, value_flags=_VALUE_FLAGS,
              command="补拉原始层", allow_positional=False)
    sys.exit(main(sys.argv[1:]))
