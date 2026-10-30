# -*- coding: utf-8 -*-
"""用 vision 静态站把 kline 原始层补齐（**只落原始层，不写库**；B 方案）。

🔴 **2026-10-30 从工作区转正**（原 `工作区/加密生产就绪_20261029/_vision补原始层.py`）：
   它被 **日更链 n2b（`加密覆盖自愈.py`）每天调用** ⇒ 属"需要第二次运行"的正式资产，
   而原位置是 `_` 前缀的可清理过程目录 —— **一旦清理工作区，n2b 就断链**。
   这正是 AGENTS.md 硬边界 1 记的那类事故（"日更链路被写进带日期的任务目录"），不许再犯。

为什么自己写这个驱动（而不是直接用 `加密日更.py --source vision`）：
  后者是"下载 **+ 直接入库**"一条链（它写 lake，绕过事实层）——
  而本项目的三层架构要求"业务层必须能从原始层+事实层重建"，
  直接写 lake 会让事实层与业务层对不上（V1~V8/C15 会红）。
  ⇒ 本驱动只做 plan+download（`_visionsrc` 的公开三步 API 的前两步），落地交给七步链。

用法：
  %PY% scripts2\落地\加密静态站补数.py --symbols all --freqs "1m,5m,15m,30m,1h,4h,8h,1d" \\
       --start 2026-10-01 --end 2026-10-29 [--threads 12] [--only-missing]
"""
import sys
import time
from datetime import date, datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, r"E:\A-data\scripts\v2")
import _cryptosrc as CS                                    # noqa: E402
import _visionsrc as VI                                    # noqa: E402

_KNOWN = ("--symbols", "--freqs", "--start", "--end", "--threads",
          "--only-missing", "--help", "-h")
_VALUE = ("--symbols", "--freqs", "--start", "--end", "--threads")
_USAGE = ("用法：加密静态站补数.py --symbols all|<A,B> --freqs <f1,f2> "
          "--start <YYYY-MM-DD> --end <YYYY-MM-DD> [--threads N] [--only-missing]")

# 硬性约定 2：`--help` 可降级、未知旗标必须拒绝（手工 `args.index()` 会把拼错的旗标
# 当成"没给这个参数"静默吞掉 —— CLI 体检 F2/F6 就是钉这个的）。
sys.path.insert(0, r"E:\A-data\scripts\v2")
from _cli import guard_argv                               # noqa: E402

args = guard_argv(known=_KNOWN, value_flags=_VALUE, usage=_USAGE,
                  command="加密静态站补数")


def opt(name, dflt=None):
    return args[args.index(name) + 1] if name in args else dflt


lo = opt("--start")
hi = opt("--end") or date.today().isoformat()
freqs = tuple((opt("--freqs") or "1m,5m,15m,30m,1h,4h,8h,1d").split(","))
threads = int(opt("--threads", "12"))
sym_arg = opt("--symbols", "all")

if not lo:
    print("bad_args: 必须给 --start")
    raise SystemExit(2)


def symbols_all():
    """复刻 `加密日更._symbols_for_vision('all')`：读 crypto.symbol_meta。"""
    sys.path.insert(0, r"E:\A-data\scripts\v2")
    from lakedb import lake_attach
    import duckdb
    con = duckdb.connect()
    lake_attach(con, "crypto", ro=True, use=True)
    return [r[0] for r in con.execute(
        "SELECT symbol FROM symbol_meta ORDER BY symbol").fetchall()]


t0 = time.time()
syms = symbols_all() if sym_arg == "all" else [s.strip().upper() for s in sym_arg.split(",") if s.strip()]
print(f"[vision] 标的 {len(syms)}｜周期 {'/'.join(freqs)}｜窗口 {lo} ~ {hi}｜线程 {threads}")
from datetime import date as _date
lo_d = _date.fromisoformat(lo)
hi_d = _date.fromisoformat(hi)
plan = VI.plan_jobs(syms, freqs, lo_d, hi_d)
b = plan["bounds"]
jobs = plan["monthly"] + plan["daily"]
print(f"[vision] 月度 {len(plan['monthly'])} + 日度 {len(plan['daily'])}｜"
      f"源侧尚未发布 {len(plan['not_yet'])}（不是失败）｜月度档到 {b['last_complete_month']}、"
      f"日度档到 {b['daily_available_until']}")
dl = VI.download(jobs, domain=CS.RAW_DOMAIN, threads=threads,
                 log=lambda m: print(m, flush=True)) if jobs else {}
print(f"[vision] 下载：ok={dl.get('ok')} skip={dl.get('skip')} 404={dl.get('missing')} "
      f"fail={dl.get('fail')}｜{dl.get('rows', 0):,} 行｜{dl.get('elapsed_s', 0)}s"
      f"｜总 {time.time() - t0:.0f}s")
for x in (dl.get("fail_detail") or [])[:5]:
    print("  ✗", x)
print("\n注意：**没有入库**（按三层架构，落地走 `加密事实层.py --plan` → `--from-raw` → `加密重建.py --load-day`）")
