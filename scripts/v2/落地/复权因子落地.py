# -*- coding: utf-8 -*-
"""
T3 · 落地_复权因子
===================
全库复权因子拉取(tushare adj_factor)→ D:/A-data/fact/adj_factor/<YYYY>.parquet
(年文件,合并去重 + 原子写;全局限速 + 分钟级限频退避)

用法:
    python 复权因子落地.py --limit 20     # 试跑
    python 复权因子落地.py                # 全量(5841 只,8 并发约 40 分钟)
    python 复权因子落地.py --补漏         # 只拉因子表里缺的标的
    python 复权因子落地.py --日期 20260918 # 按日增量:1 请求拉全市场当日
                                           # ⚠ 参数名是 --日期,传 --date 会误触全量
"""
# ── stdout/stderr 编码兜底（2026-09-30 CLI 审计 P0-1）─────────────────────────
# Windows 下 stdout 为管道/文件时 Python 按 locale(cp936) 编码，打印 ✓/✗/⚠ 会
# UnicodeEncodeError → rc=1 且 --json envelope 丢失（实测 5 例）。统一转 UTF-8。
import sys as _sys_enc
for _stream in (_sys_enc.stdout, _sys_enc.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
_KNOWN_FLAGS = ('--json', '--limit', '--日期', '--补漏')   # CLI 参数白名单（2026-09-30 审计 P0-2）

import os, sys, time, json, random, threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import pandas as pd

for k in ["HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"]:
    os.environ.pop(k, None)

sys.path.insert(0, r"E:\A-data\scripts\v2")
from lakedb import lake_attach, notify_backup            # noqa: E402

URL = "https://t.xiaodefa.top/"
ROOT = Path(r"E:\A-data")
sys.path.insert(0, str(ROOT / "scripts" / "v2"))
from 路径 import RAW_ROOT, FACT_ROOT  # noqa: E402  (2026-10-17 三层架构迁移)
OUT_DIR = FACT_ROOT / "adj_factor"


def _token():
    """tushare token(2026-09-26 审查 P0-3 出库):本地不入库文件 *.local 优先,其次环境变量"""
    p = ROOT / "tushare_token.local"
    if p.exists():
        return p.read_text(encoding="utf-8").strip()
    t = os.environ.get("TUSHARE_TOKEN", "").strip()
    if t:
        return t
    raise SystemExit("缺少 tushare token:写 E:/A-data/tushare_token.local 或设 TUSHARE_TOKEN")


TOKEN = _token()


def all_codes():
    """标的全集(含退市):业务层 lake 的 stock_universe。
    2026-09-26 审查 P0-5:原来源 parquet/1min 已随 v1 退役删除,glob 得空集 → 静默零拉取。
    2026-09-28 起:业务层 = ducklake(minute_v2.duckdb 已退役)。"""
    import duckdb
    con = duckdb.connect()
    lake_attach(con, "biz", alias="bizck", ro=True)
    try:
        rows = con.execute("SELECT ts_code FROM bizck.stock_universe").fetchall()
    finally:
        con.close()
    return sorted(r[0] for r in rows)
JOBS = 8
RETRY = 4
RATE0 = 240.0        # 起始全局限速(请求/分钟);撞限频自适应下调
MAX_INTERVAL = 3.0   # 单请求间隔上限(秒)

_tls = threading.local()
_lock = threading.Lock()
_done = 0
_interval = [60.0 / RATE0]   # 当前全局请求间隔(自适应)
_next_t = [0.0]
_pace = threading.Lock()


def throttle():
    """全局令牌节流:任意两次请求间隔不小于 _interval"""
    with _pace:
        now = time.monotonic()
        t = max(now, _next_t[0])
        _next_t[0] = t + _interval[0]
    if t > now:
        time.sleep(t - now)


def slow_down():
    """撞限频:全局降速 1.5 倍(封顶 MAX_INTERVAL)"""
    with _pace:
        _interval[0] = min(_interval[0] * 1.5, MAX_INTERVAL)


def speed_up():
    """连续顺畅时缓慢恢复起始速率"""
    with _pace:
        _interval[0] = max(_interval[0] * 0.95, 60.0 / RATE0)


def atomic_parquet(g, f):
    """原子落盘:写 .tmp 再 os.replace,中途断电不损坏原文件"""
    tmp = f.with_name(f.name + ".tmp")
    g.to_parquet(tmp, index=False)
    os.replace(tmp, f)


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("复权因子落地")


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)
    _LOG.info(msg, quiet=True)   # 只落盘：人读那行仍由上面的 print 出


def emit_json(as_json, ok, data=None, code="", msg=""):
    """机器接口:--json 时末尾输出 envelope schema=1(参数名零改动,只加不改)"""
    if not as_json:
        return
    # 2026-12-01（DEF-20261110-37）：改走共享层正本 `_cli.emit_envelope` ——
    # 成功态**逐字节一致**；失败态按契约 §1.A 补 `error{code,message}` + 扁平 `code`/`msg`。
    from _cli import emit_envelope                              # noqa: PLC0415
    emit_envelope("复权因子落地", ok, data=data, code=code, msg=msg, ensure_ascii=True)


def get_pro():
    if not hasattr(_tls, "pro"):
        import tushare as ts
        p = ts.pro_api(TOKEN)
        p._DataApi__http_url = URL
        _tls.pro = p
    return _tls.pro


def fetch_one(code, retry=RETRY):
    for i in range(retry):
        throttle()
        try:
            df = get_pro().adj_factor(
                ts_code=code, start_date="20090101", end_date="20991231")
            if df is not None and not df.empty:
                speed_up()
                return df
            return pd.DataFrame()
        except Exception as e:
            msg = str(e)
            if i == retry - 1:
                with _lock:
                    log(f"  FAIL {code}: {msg[:80]}")
            if "过快" in msg or "频率" in msg:
                # 限频窗口是分钟级:退避 30~45s 躲到窗口重置,并全局降速
                slow_down()
                time.sleep(30 + random.uniform(0, 15))
            else:
                time.sleep(2 ** (i + 1))
    return pd.DataFrame()


def main_by_date(dates):
    """增量模式:按交易日拉全市场因子(每日 1 个请求),合并进当年文件;返回 (成功日, 空日)"""
    ok_days, empty_days = [], []
    for date in dates:
        date = date.strip()
        if not date:
            continue
        y = date[:4]
        f = OUT_DIR / f"{y}.parquet"
        throttle()
        df = get_pro().adj_factor(trade_date=date)
        if df is None or df.empty:
            log(f"  {date}: 无数据(非交易日或未发布)")
            empty_days.append(date)
            continue
        g = df.copy()
        if f.exists():
            old = pd.read_parquet(f)
            g = pd.concat([old, g], ignore_index=True).drop_duplicates(
                subset=["ts_code", "trade_date"])
        atomic_parquet(g.sort_values(["ts_code", "trade_date"]), f)
        ok_days.append(date)
        log(f"  {date}: 合并后 {len(g):,} 行 → {f.name}")
    log("BY-DATE DONE ✓")
    # 数据写方钩子：让 backup auto 判断要不要打快照（锚点变了才打）
    notify_backup()
    return ok_days, empty_days


def main(limit=0, patch=False, by_date="", as_json=False):
    # 🔴 **退役守卫（2026-10-19，缺陷单 DEF-20261019-04 收尾批）**
    #    ① 它是 **tushare 死通道**（官方 40101 / 自建代理 token 已过期）⇒ 一行也取不到；
    #    ② 它**不在任何执行链**（日更③ = `复权因子xdxr.py`，走通达信免费源）；
    #    ③ 更要紧的：它与在役的 `复权因子xdxr.py` **写同一个目录** `D:\A-data\fact\adj_factor`
    #       ⇒ 一旦哪天 token 复活、有人顺手跑它，就是**两套口径混源进同一年 parquet**，
    #       而现有 xdxr 判据只看"事件"、看不见"因子混源"。
    #    ⇒ 默认拒绝执行（rc=2）；确要按旧口径跑加 `--force-legacy`。
    if "--force-legacy" not in sys.argv:
        log("bad_args: 本脚本已退役（2026-10-19）—— tushare 死通道 + 与 复权因子xdxr.py 写同一目录"
            "（会混源）。替代入口：落地\\复权因子xdxr.py；"
            "风险警告：旧口径与 xdxr 因子混源进同一年 parquet，判据只看事件、看不见混源；"
            "确要按旧口径跑，加 --force-legacy")
        return 2
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if by_date:
        ok_days, empty_days = main_by_date(by_date.split(","))
        emit_json(as_json, bool(ok_days), {
            "mode": "by_date", "ok_days": ok_days, "empty_days": empty_days,
        }, code="no_data", msg=f"全部 {len(empty_days)} 日无数据(非交易日或未发布)")
        return 0 if ok_days else 1
    codes = all_codes()
    if limit:
        codes = codes[:limit]
    if patch:
        # 补漏模式:跳过因子表里已有的标的,只拉缺的
        have = set()
        for f in OUT_DIR.glob("*.parquet"):
            have.update(pd.read_parquet(f, columns=["ts_code"])["ts_code"].unique())
        before = len(codes)
        codes = [c for c in codes if c not in have]
        log(f"补漏模式:标的 {before} → 缺失 {len(codes)} 只")
    log(f"标的 {len(codes)} 只,并发 {JOBS}")

    frames, fails = [], []
    t0 = time.time()
    with ThreadPoolExecutor(JOBS) as ex:
        futs = {ex.submit(fetch_one, c): c for c in codes}
        for fut in as_completed(futs):
            code = futs[fut]
            df = fut.result()
            if df is not None and not df.empty:
                frames.append(df)
            else:
                fails.append(code)
            _done = frames.__len__() + fails.__len__()
            if _done % 200 == 0:
                log(f"  {_done}/{len(codes)}  已用 {time.time()-t0:.0f}s")

    if not frames:
        log("！未取到任何因子数据,终止")
        emit_json(as_json, False, code="no_data", msg="未取到任何因子数据,终止")
        return 1
    all_df = pd.concat(frames, ignore_index=True)
    all_df["year"] = all_df["trade_date"].astype(str).str[:4]
    log(f"拉取完成 {len(all_df):,} 行 / 失败 {len(fails)} 只 / 耗时 {time.time()-t0:.0f}s")
    if fails:
        log(f"  失败清单: {fails[:10]}{'…' if len(fails) > 10 else ''}")

    for y, g in all_df.groupby("year"):
        f = OUT_DIR / f"{y}.parquet"
        g = g.drop(columns=["year"])
        if f.exists():                      # 合并已有(防止部分重拉覆盖全量)
            old = pd.read_parquet(f)
            g = pd.concat([old, g], ignore_index=True).drop_duplicates(
                subset=["ts_code", "trade_date"])
        atomic_parquet(g.sort_values(["ts_code", "trade_date"]), f)
        log(f"  {y}.parquet  {len(g):,} 行  {f.stat().st_size/1024**2:.1f} MB")
    log("T3 DONE ✓")
    # 数据写方钩子：让 backup auto 判断要不要打快照（锚点变了才打）
    notify_backup()
    emit_json(as_json, not fails, {
        "mode": "full", "rows": len(all_df), "codes": len(codes),
        "failed_codes": len(fails), "elapsed_s": round(time.time() - t0),
    }, code="partial_fail",
        msg=f"{len(fails)} 只拉取失败(前 10: {fails[:10]})")
    return 1 if fails else 0


if __name__ == "__main__":
    # CLI 守卫（2026-09-30 CLI 审计 P0-2）：-h/--help 打印用法退出 0；未知旗标 bad_args 退出 2
    # （此前既不认 --help、也不拦未知参数，传 --help 会直接执行主流程）
    import os as _os_cli, sys as _sys_cli
    _sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
    from _cli import guard_argv as _guard_argv
    _guard_argv(_KNOWN_FLAGS, __doc__, value_flags=('--limit', '--日期'), command='复权因子落地',
                allow_positional=False)
    limit = 0
    patch = "--补漏" in sys.argv
    as_json = "--json" in sys.argv
    by_date = ""
    if "--日期" in sys.argv:
        by_date = sys.argv[sys.argv.index("--日期") + 1]
    if "--limit" in sys.argv:
        limit = int(sys.argv[sys.argv.index("--limit") + 1])
    sys.exit(_LOG.run(main, limit, patch, by_date, as_json))
