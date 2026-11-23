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
  %PY% scripts\v2\落地\加密静态站补数.py --symbols all --freqs "1m,5m,15m,30m,1h,4h,8h,1d" \\
       --start 2026-10-01 --end 2026-10-29 [--threads 12] [--only-missing]
"""
import sys
import time
from datetime import date, datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
# 2026-10-31（门禁「跨盘一致性」D1）：新文件**不许写死盘符** —— 用 __file__ 推导 scripts\v2。
_V2 = Path(__file__).resolve().parent.parent               # scripts\v2
sys.path.insert(0, str(_V2))
import _cryptosrc as CS                                    # noqa: E402
import _visionsrc as VI                                    # noqa: E402

_KNOWN = ("--symbols", "--freqs", "--start", "--end", "--threads",
          "--only-missing", "--dry-run", "--self-test", "--help", "-h")
_VALUE = ("--symbols", "--freqs", "--start", "--end", "--threads")
_USAGE = ("用法：加密静态站补数.py --symbols all|<A,B> --freqs <f1,f2> "
          "--start <YYYY-MM-DD> --end <YYYY-MM-DD> [--threads N] [--only-missing] [--dry-run]\n"
          "  --dry-run 真只读：只打计划，**不下载、不落原始层**（唯一写点 = _visionsrc.download）")

# 硬性约定 2：`--help` 可降级、未知旗标必须拒绝（手工 `args.index()` 会把拼错的旗标
# 当成"没给这个参数"静默吞掉 —— CLI 体检 F2/F6 就是钉这个的）。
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

def _self_test() -> int:
    """离线自检（不联网、不连库）：钉住 `plan_jobs` 的月度/日度切法与 url/day 形态。

    为什么这几条值得钉：`_visionsrc.plan_jobs` 的切法错了，两种后果都**静默**——
      · 本该日度却用月度 ⇒ **把范围外的日子带进原始层**（cover 撒谎，污染下游全部判据）；
      · 本该月度却用日度 ⇒ 多下几十倍文件，且首尾不完整月会缺数。
    5 条：① 整月切月度 ② 不完整月切日度且不带范围外日子 ③ 未来日 not_yet 不下
         ④ url 形态 ⑤ job 带原始层目录日 `day`
    """
    from datetime import date as _d
    bad: list = []

    def ck(name: str, cond: bool, got: str = "") -> None:
        if not cond:
            bad.append(f"{name}（{got}）")

    TODAY = _d(2026, 10, 30)                       # 固定 today ⇒ not_yet 判定可复现
    # 8 月**整月**（⇒ 月度）+ 9 月**只到 15 日**（⇒ 尾不完整 ⇒ 日度）。
    # ⚠️ 别写成 [8-1, 9-30]：9 月对 today=10-30 而言**已经完整**，那样 daily 会是 0
    #    —— 本自检第一版就是这么错的，被 ② 当场抓出来。
    lo, hi = _d(2026, 8, 1), _d(2026, 9, 15)
    p = VI.plan_jobs(["BTCUSDT"], ["1h"], lo, hi, today=TODAY)
    mon, day = p["monthly"], p["daily"]

    ck("①整月切月度", any(j["kind"] == "monthly" and str(j["start"]).startswith("2026-08")
                     for j in mon), f"monthly={len(mon)}")
    ck("②不完整月切日度", bool(day), f"daily={len(day)}")
    oob = [j for j in day if not (lo <= _d.fromisoformat(str(j["day"])) <= hi)]
    ck("②日度不带范围外日子", not oob, f"{oob[:2]}")
    p2 = VI.plan_jobs(["BTCUSDT"], ["1h"], _d(2026, 10, 29), _d(2026, 10, 31), today=TODAY)
    ck("③未来日进 not_yet 不下", bool(p2["not_yet"]), f"not_yet={len(p2['not_yet'])}")
    allj = mon + day
    badurl = [j["url"] for j in allj if "-" not in j["url"].rsplit("/", 1)[-1]
              or not j["url"].endswith(".zip")]
    ck("④url 形态", not badurl, f"{badurl[:1]}")
    ck("⑤job 带原始层目录日", all("day" in j for j in allj), f"{allj[:1]}")

    # ⑥ 真只读实证：`--dry-run` 跑一次，**原始层文件的 (size, mtime, sha256) 一个都不许变**
    #    病灶（2026-11-19 CLI 体检 W11）：本脚本把"只落原始层"当干跑，快照上却没有 `--dry-run`
    #    ⇒ 补旗标的同时必须证明它**真的不写**（不是把旗标收下就完事）。
    #    取一段与当天无关的老窗口（2026-06-01/02 × BTCUSDT × 1d），与 cryptobatch 互不干扰。
    import hashlib as _hl
    import subprocess as _sp
    import sys as _sys
    _root = Path(__file__).resolve().parents[2]               # E:\A-data
    _raw = _root / "raw" / "crypto" if (_root / "raw" / "crypto").exists() else None
    try:
        from 路径 import RAW_ROOT as _RR                      # noqa: PLC0415
        _raw = Path(_RR) / "crypto"
    except Exception:                                        # noqa: BLE001
        pass

    def _snap():
        out = []
        if _raw is None or not _raw.exists():
            return out
        for d in sorted(_raw.glob("2026-06*")):
            if not d.is_dir():
                continue
            for f in sorted(d.glob("BTCUSDT*.gz")):
                try:
                    h = _hl.sha256(f.read_bytes()).hexdigest()
                except Exception:                            # noqa: BLE001
                    h = "?"
                out.append((str(f.relative_to(_raw)), f.stat().st_size,
                            f.stat().st_mtime_ns, h))
        return out

    _before = _snap()
    _cmd = [_sys.executable, str(Path(__file__).resolve()), "--dry-run",
            "--symbols", "BTCUSDT", "--freqs", "1d",
            "--start", "2026-06-01", "--end", "2026-06-02"]
    try:
        _r = _sp.run(_cmd, capture_output=True, text=True, encoding="utf-8",
                     errors="replace", timeout=180)
        _co = (_r.stdout or "") + (_r.stderr or "")
        ck("⑥--dry-run 退出码 0", _r.returncode == 0, f"rc={_r.returncode}｜{_co[-200:]}")
        ck("⑥--dry-run 打了计划与【dry-run】", "【dry-run】" in _co, _co[-200:])
        ck("⑥--dry-run 没调下载（无 `下载：ok=` 行）", "下载：ok=" not in _co, _co[-200:])
    except Exception as _e:                                  # noqa: BLE001
        ck("⑥--dry-run 子进程可跑", False, repr(_e))
    _after = _snap()
    ck("⑥原始层 mtime/hash 前后一致（真只读）", _before == _after,
       f"before={len(_before)} after={len(_after)}｜"
       f"diff={[x for x in _after if x not in _before][:2]}")
    # 负例化身：把下面 `if "--dry-run" in args:` 那段早退删掉 ⇒ 子进程会真下载 ⇒ ⑥ 变红。

    # ⑦ 接线顺序钉（纯源码断言）：干跑早退必须在 `VI.download(` **之前**、且真的 exit
    _src = Path(__file__).resolve().read_text(encoding="utf-8")
    _i_dry = _src.find('if "--dry-run" in args:')
    _i_dl = _src.find("VI.download(")
    ck("⑦干跑早退在 VI.download 之前", 0 < _i_dry < _i_dl, (_i_dry, _i_dl))
    ck("⑦干跑分支真的退出（不往下跑）",
       _i_dry > 0 and "SystemExit(0)" in _src[_i_dry:_i_dry + 600], "no SystemExit(0)")
    # 负例化身：把早退分支里的 `raise SystemExit(0)` 删掉 ⇒ "干跑"会继续往下走 ⇒ ⑦ 必红。

    if bad:
        print("✗ self-test 失败：")
        for b in bad:
            print("   -", b)
        return 1
    print("✓ self-test 全部通过（5+4+2 条：整月切月度/不完整月切日度/不带范围外日子/"
          "未来日 not_yet/url 与 day 形态；--dry-run 真只读（rc/计划行/无下载/mtime·sha256 不变）；"
          "早退顺序与真退出）")
    return 0


if "--self-test" in args:
    raise SystemExit(_self_test())

if not lo:
    print("bad_args: 必须给 --start")
    raise SystemExit(2)


def symbols_all():
    """复刻 `加密日更._symbols_for_vision('all')`：读 crypto.symbol_meta。"""
    sys.path.insert(0, str(_V2))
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
if "--dry-run" in args:
    # 真只读早退：**唯一写点**是 `VI.download` → `原始层.write`，所以干跑就停在它之前。
    # ⚠️ 别把 `--dry-run` 做成"把 download 的 jobs 传空"：那会连 404/not_yet 的判定与
    #   读回抽验都不跑，看起来干跑、其实少验了一层；这里保持"计划照算、写点跳过"。
    print(f"[vision] 【dry-run】不下载、不落原始层：计划 {len(jobs)} 个 job"
          f"（标的 {len(syms)} × 周期 {'/'.join(freqs)} × 窗口 {lo} ~ {hi}）；"
          f"要真跑去掉 --dry-run（本脚本只落原始层、**不入库**）")
    raise SystemExit(0)
dl = VI.download(jobs, domain=CS.RAW_DOMAIN, threads=threads,
                 log=lambda m: print(m, flush=True)) if jobs else {}
print(f"[vision] 下载：ok={dl.get('ok')} skip={dl.get('skip')} 404={dl.get('missing')} "
      f"fail={dl.get('fail')}｜{dl.get('rows', 0):,} 行｜{dl.get('elapsed_s', 0)}s"
      f"｜总 {time.time() - t0:.0f}s")
for x in (dl.get("fail_detail") or [])[:5]:
    print("  ✗", x)

# ── 写后读回核对（AGENTS.md 硬约束：落盘路径不能只信返回值）──────────────────
# 为什么放在本文件：真正的字节写入发生在 `_visionsrc.download → 原始层.write`，本文件是**驱动**。
# 不读回就等于只信下游返回的 ok。这里按域抽查「原始层能否逐字节读回」（`原始层.verify`：
# gunzip 后的 sha256 == `.meta` 登记的 payload_sha256），校验不过以 rc=1 退出 ——
# "落完就说成功"是不许的。顺带让门禁「原始层接入」看见本脚本确实落在原始层上（不是"取源未落"）。
import 原始层 as RAWLAYER                                   # noqa: E402

# 抽样而非全量：`since=lo` 把范围压到本次补数窗口，`limit` 封顶 —— 全量 verify 会把日更
# 链（n2b 每天调本脚本）拖成分钟级，得不偿失；抽到的每一份仍然是**逐字节**校验。
_v = (RAWLAYER.verify(CS.RAW_DOMAIN, since=lo, limit=200) if dl.get("ok")
      else {"ok": None, "checked": 0})
print(f"[vision] 原始层读回抽验（域 {CS.RAW_DOMAIN}，自 {lo} 起最多 200 份）："
      f"checked={_v.get('checked')} ok={_v.get('ok')}"
      + ("" if _v.get("ok") in (True, None) else f" ✗ 坏件 {(_v.get('bad') or [])[:3]}"))
if _v.get("ok") is False:
    raise SystemExit(1)

print("\n注意：**没有入库**（按三层架构，落地走 `加密事实层.py --plan` → `--from-raw` → `加密重建.py --load-day`）")
