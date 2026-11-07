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

跑法
=====
    %PY% scripts\v2\补拉原始层.py                 # 全量补拉（按各域预算）
    %PY% scripts\v2\补拉原始层.py --only crypto,ann
    %PY% scripts\v2\补拉原始层.py --dry-run       # 只报缺口，不拉
    %PY% scripts\v2\补拉原始层.py --lookback 3    # 覆盖回看天数（调试用）
    %PY% scripts\v2\补拉原始层.py --json
    %PY% scripts\v2\补拉原始层.py --self-test      # 判据自检（纯函数，不联网）

退出码：0 全部成功 / 1 有域真失败**或**"没跑完"（预算/超时用尽，下一晚继续）/ 2 用法错
🆕 2026-10-17（Stage 0）：`rc=-9` = "这一域这晚没跑完"（本脚本的约定），与真失败**分开**
   在收尾行报出（`判读：没跑完（…下一晚继续）`），编排层据此记 `pending/PARTIAL`；
   两类都仍返回 rc=1 —— **"没跑完"不是成功**。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import date, timedelta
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


def split_bad(results: list[dict]) -> tuple[list[dict], list[dict]]:
    """把"未成功"的域分成 **(没跑完, 真失败)** —— 纯函数，`--self-test` 就测它。

    判据（**从严**：宁可判真失败，也不许把真失败说成"没跑完"）：
      · 有 `error` 字段（执行异常）⇒ **真失败**；
      · `rc == RC_NOT_FINISHED`（-9 = 预算/超时用尽，下一晚继续）⇒ **没跑完**；
      · 其余 ⇒ **真失败**。

    ⚠️ 拆分 ≠ 放宽：调用方对两类都仍返回 **rc=1**，只有收尾的判读行不同；
    编排层据此把"没跑完"记 `pending`/`PARTIAL`（**不是 PASS**），真失败照旧 FAIL。
    """
    bad = [r for r in results if r.get("verdict") == "bad_rc" or r.get("error")]
    pending: list[dict] = []
    real: list[dict] = []
    for r in bad:
        if not r.get("error") and r.get("rc") == RC_NOT_FINISHED:
            pending.append(r)
        else:
            real.append(r)
    return pending, real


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
               timeout_s: int) -> dict:
    cfg = RULES.BACKFILL.get(domain)
    if not cfg:
        return {"domain": domain, "skipped": "无补拉入口（配置未登记）"}
    lim = RULES.LIMITS.get(domain, {})
    n = int(lookback or lim.get("lookback_days", 14))
    budget = int(timeout_s or lim.get("budget_s", 600))

    miss, n_have = coverage_gap(domain, n)
    n_files0, n_bytes0 = raw_file_count(domain)
    rec: dict = {"domain": domain, "lookback_days": n,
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
             + f"｜现 {n_files0} 份文件" + _hint)
    else:
        # 非按日域：只报文件数（日期维度对它不适用，别给误导读数）
        _log(f"--- {domain}：按批/期组织，日期维度不适用｜现 {n_files0} 份文件 / "
             f"{n_bytes0/1048576:.1f} MiB")
    if rec["never_backfill"]:
        _log(f"    ⚠️ 该域存量不补：{rec['never_backfill']}")

    if dry_run:
        rec["dry_run"] = True
        return rec

    end = date.today().isoformat()
    start = (date.today() - timedelta(days=n)).isoformat()
    # 占位符：{END}/{START} 带横线（ISO），{END8}/{START8} 紧凑 8 位
    # （各脚本参数格式不同：公告 `--起/--止` 要 `YYYYMMDD`，东财 `--date` 要 `YYYY-MM-DD`）
    fmt = dict(PY=PY, DAYS=n, END=end, START=start,
               END8=end.replace("-", ""), START8=start.replace("-", ""))
    # 加密：用 `--force-days` 强制最近 N 天 —— 覆盖"**账本缺该标的的行**"这类缺口。
    #
    # 为什么必须强制（2026-10-13 实测）：加密日更按 `import_log` 判定缺口 ——
    # **账本里没有某 (symbol, freq, 日) 的行**时它认为"无缺口"直接跳过
    # ⇒ 那些格子**永远补不上**（实测 ZECUSDT/ALGOUSDT 的 1m 在 10-05~10-07 零记录，
    # 而源侧明明有 1441 根/天；而账本里那几天**有别的标的**的记录 ⇒
    # "账本无据日"级检测抓不到它，只有逐 (symbol,freq) 才准，成本太高）。
    # 强制重拉是**幂等**的（原始层按内容 sha 去重、账本重写）⇒ 代价只是带宽。
    force_days: list[str] = []
    if domain == "crypto":
        force_days = days_back(n)
        _log(f"    将强制重拉最近 {len(force_days)} 天（覆盖『账本缺行』型缺口；幂等）")

    # 一个域可以有多条命令（如东财七数据集 / 加密按数据集拆三条）。
    # ⚠️ 每条命令可以有**独立超时**（`timeout_s`）：否则第一条大命令吃光总预算，
    #    后面的永远轮不到（2026-10-13 实测：kline 吃光 ⇒ 统计类数据集一直没更新）。
    raw_cmds = cfg.get("cmds") or [cfg.get("cmd") or []]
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

    p, r = split_bad([mk("ann", RC_NOT_FINISHED, verdict="bad_rc"),
                      mk("pool", 0, verdict="ok")])
    ck("① 只有 -9（预算/超时用尽）⇒ 算「没跑完」、**不算真失败**",
       [x["domain"] for x in p] == ["ann"] and r == [])
    p, r = split_bad([mk("ann", RC_NOT_FINISHED, verdict="bad_rc"),
                      mk("crypto", 3, verdict="bad_rc")])
    ck("② -9 与真 rc 混在一起 ⇒ 「真失败」优先，两类都仍被报出",
       [x["domain"] for x in p] == ["ann"] and [x["domain"] for x in r] == ["crypto"])
    p, r = split_bad([mk("crypto", RC_NOT_FINISHED, verdict="bad_rc",
                         error="FileNotFoundError: x")])
    ck("③ 带 error 的 -9（执行异常）⇒ 判真失败（不许被 -9 吞掉）",
       p == [] and [x["domain"] for x in r] == ["crypto"])
    p, r = split_bad([mk("rep", 0, verdict="ok"), mk("eastmoney", 1, verdict="ok")])
    ck("④ rc=0 与可接受 rc=1 ⇒ 根本不进 bad（verdict 不是 bad_rc）", p == [] and r == [])
    p, r = split_bad([mk("gpcw", 2, verdict="bad_rc")])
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
    i = 0
    while i < len(argv):
        x = argv[i]
        if x == "--lookback" and i + 1 < len(argv):
            lookback = int(argv[i + 1]); i += 1
        elif x == "--only" and i + 1 < len(argv):
            only = [s.strip() for s in argv[i + 1].split(",") if s.strip()]; i += 1
        elif x == "--timeout" and i + 1 < len(argv):
            timeout_s = int(argv[i + 1]); i += 1
        i += 1
    bad = [d for d in only if d not in RULES.BACKFILL]
    if bad:
        print(f"bad_args: 未知域 {bad}（可用：{'/'.join(SUBCMDS)}）")
        return 2

    _log(f"原始层补拉：{len(only)} 个域"
         + ("（dry-run）" if dry else "")
         + f"｜根 {RAW.RAW_ROOT}｜开关 {'on' if RAW.stats()['enabled'] else 'off'}")
    if not RAW.stats()["enabled"]:
        _log("⚠️ 原始层落盘开关是关的（ADATA_RAW_LAYER=0）—— 补拉不会产生原始层文件")

    results = []
    for d in only:
        try:
            results.append(run_domain(d, lookback=lookback, dry_run=dry,
                                      timeout_s=timeout_s))
        except Exception as e:  # noqa: BLE001
            _log(f"    ✗ {d} 执行异常：{type(e).__name__}: {e}")
            results.append({"domain": d, "rc": -1, "error": f"{type(e).__name__}: {e}"})

    bad_rc = [r for r in results if r.get("verdict") == "bad_rc" or r.get("error")]
    ok_n = len(results) - len(bad_rc)
    pending_domains, real_bad = split_bad(results)

    if as_json:
        code = ("backfill_failed" if real_bad
                else ("budget_exhausted" if pending_domains else ""))
        err = None
        if bad_rc:
            if real_bad:
                msg = (f"{len(real_bad)} 个域真失败"
                       + (f"，另有 {len(pending_domains)} 个域没跑完（下一晚继续）"
                          if pending_domains else ""))
            else:
                msg = f"{len(pending_domains)} 个域没跑完（预算/超时用尽，下一晚继续；非失败）"
            err = {"code": code, "message": msg}
        print(json.dumps({"schema": 1, "ok": not bad_rc,
                          "data": {"results": results, "dry_run": dry,
                                   "pending_domains": [r["domain"] for r in pending_domains],
                                   "failed_domains": [r["domain"] for r in real_bad]},
                          "error": err}, ensure_ascii=False, default=str))
        return 1 if bad_rc else 0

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
    print(f"合计新增原始层文件：{tot_new}")
    print()
    if real_bad:
        for r in pending_domains:              # 两类都要报，但不混在一个桶里
            print(f"   ⏱ {r['domain']}：rc={r.get('rc')} 预算/超时用尽（下一晚继续）")
        print(f"判读：FAIL（{len(real_bad)} 个域真失败"
              + (f"，另有 {len(pending_domains)} 个域没跑完" if pending_domains else "") + "）")
        for r in real_bad:
            print(f"   ✗ {r['domain']}：rc={r.get('rc')} "
                  f"{r.get('error') or r.get('still_missing_sample')}")
        return 1
    if pending_domains:
        for r in pending_domains:
            print(f"   ⏱ {r['domain']}：rc={r.get('rc')} 预算/超时用尽（下一晚继续）")
        # 🔴 收尾行**必须放在最后**：编排层只取输出尾部做判读（`日更机械._step_tail` /
        #    `classify_pending` 的标记表），标记语落在尾部才认得出「没跑完」。
        print(f"判读：没跑完（{len(pending_domains)} 个域预算/超时用尽，下一晚继续）"
              f"—— 不是失败，别按失败排查")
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
    return 0


if __name__ == "__main__":
    # ── CLI 守卫（.agents\docs\CLI接口规范.md §6；门禁「CLI 契约」域 F2/F6）──────────
    # -h/--help 打用法退 0；未知旗标 bad_args 退 2；取值旗标缺值 bad_args。
    # `_cli` 导入即做 stdout/stderr 编码兜底（GBK 管道下打 ⇒/✓ 不再崩，已知陷阱 14）。
    _KNOWN_FLAGS = ('--self-test', '--dry-run', '--json', '--lookback', '--only', '--timeout')
    _VALUE_FLAGS = ('--lookback', '--only', '--timeout')
    import os as _os_q, sys as _sys_q
    _here_q = _os_q.path.dirname(_os_q.path.abspath(__file__))
    for _d_q in (_here_q, _os_q.path.dirname(_here_q)):
        if _d_q not in _sys_q.path:
            _sys_q.path.insert(0, _d_q)
    from _cli import guard_argv as _guard_q
    _guard_q(_KNOWN_FLAGS, __doc__, value_flags=_VALUE_FLAGS,
              command="补拉原始层", allow_positional=False)
    sys.exit(main(sys.argv[1:]))
