# -*- coding: utf-8 -*-
"""
T1 · 落地_日切片
=================
日更拉取:检测事实层缺失的交易日 → 按标的拉取区间 → 按日聚合 →
写入事实层日切片(parquet_v2/1min/<YYYY-MM>/<YYYY-MM-DD>.parquet,全市场单日)

与旧拉取器的差异:输出从「按标的全历史文件」改为「按日切片」,
判断缺失也从 footer 上限改为「日文件存在性 + 月文件覆盖」。

用法:
    python 日切片落地.py --dry-run      # 预览缺失日
    python 日切片落地.py                # 正式落地
    python 日切片落地.py --回溯天数 1   # 重拉最后 1 个交易日(合并去重)
    python 日切片落地.py --limit 50     # 试跑(只拉前 50 只)
注:重拉「已入库(import_log)」的日切片后,业务层不会自动跟上——
   需删除该日 minute_1_adj + import_log 记录再 build-biz --date(见 AGENTS 已知陷阱)。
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

import os, sys, time, threading, argparse
from datetime import datetime
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
import pandas as pd

for k in ["HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"]:
    os.environ.pop(k, None)

sys.path.insert(0, r"E:\A-data\scripts\v2")
from lakedb import notify_backup                         # noqa: E402
from 交易日历 import load_calendar_or_exit               # noqa: E402

URL = "https://t.xiaodefa.top/"
ROOT = Path(r"E:\A-data")
sys.path.insert(0, str(ROOT / "scripts" / "v2"))
from 路径 import RAW_ROOT, FACT_ROOT  # noqa: E402  (2026-10-17 三层架构迁移)
OUT_DIR = FACT_ROOT / "1min"
META_DIR = ROOT / "元数据"
JOBS = 8
COLS = ["ts_code", "trade_time", "open", "high", "low", "close", "vol", "amount"]
MAX_MISSING = 40                             # 缺失日超过此数视为异常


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
    2026-09-26 审查 P0-5:原来源 parquet/1min 文件名已随 v1 退役删除,glob 得空集
    → 补历史日时静默零拉取。stock_universe 5904 只(含退市 341)与 v1 全集等价。
    2026-09-28 起:业务层 = ducklake(minute_v2.duckdb 已退役)。"""
    import duckdb
    con = duckdb.connect()
    con.execute("LOAD ducklake")
    con.execute("LOAD sqlite")
    con.execute("ATTACH 'ducklake:sqlite:E:/A-data/ducklake/catalog.db' "
                "AS bizck (DATA_PATH 'E:/A-data/ducklake/data', READ_ONLY)")
    try:
        rows = con.execute("SELECT ts_code FROM bizck.stock_universe").fetchall()
    finally:
        con.close()
    return sorted(r[0] for r in rows)

_tls = threading.local()


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("日切片落地")


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)
    _LOG.info(msg, quiet=True)   # 只落盘：人读那行仍由上面的 print 出


def get_pro():
    if not hasattr(_tls, "pro"):
        import tushare as ts
        p = ts.pro_api(TOKEN)
        p._DataApi__http_url = URL
        _tls.pro = p
    return _tls.pro


def trade_days():
    """完整交易日(YYYYMMDD);15:30 前不含当日,避免把未走完的行情当完整日"""
    cal = load_calendar_or_exit(cmd="日切片落地", log=log)   # fail-closed：日历过期即 rejected
    days = sorted(cal[cal["is_open"] == 1]["cal_date"].astype(str).tolist())
    now = datetime.now()
    today = now.strftime("%Y%m%d")
    if now.hour < 15 or (now.hour == 15 and now.minute < 30):
        days = [d for d in days if d < today]
    else:
        days = [d for d in days if d <= today]
    return days


def coverage():
    """事实层已覆盖的交易日:
    子目录含 data.parquet(月归档)= 整月覆盖;否则按日文件逐日计"""
    month_cover, day_have = set(), set()
    for d_dir in OUT_DIR.glob("*"):
        if not d_dir.is_dir():
            continue
        ym = d_dir.name.replace("-", "")
        if len(ym) != 6 or not ym.isdigit():
            continue
        if (d_dir / "data.parquet").exists():
            month_cover.add(ym)
        else:
            for f in d_dir.glob("*.parquet"):
                d = f.stem.replace("-", "")
                if len(d) == 8 and d.isdigit():
                    day_have.add(d)
    return month_cover, day_have


def missing_days(days, back_days=0):
    month_cover, day_have = coverage()
    missing = [d for d in days if d[:6] not in month_cover and d not in day_have]
    if back_days > 0 and missing:
        idx = days.index(missing[0])
        for d in days[max(0, idx - back_days):idx]:
            if d not in missing:
                missing = [d] + missing
    return missing


def fetch_code(code, s, e):
    """拉单只标的区间;失败重试(限频加倍等待)"""
    pro = get_pro()
    last = ""
    for attempt in range(3):
        try:
            d = pro.stk_mins(ts_code=code, freq="1min", start_date=s, end_date=e)
            time.sleep(0.02)
            return d
        except Exception as ex:
            last = str(ex)[:100]
            wait = 4 * (attempt + 1) if ("频率" in last or "超限" in last) else 1.5 * (attempt + 1)
            time.sleep(wait)
    return None


def write_day(d, df):
    """写单个日切片(原子;已存在则合并去重)"""
    ym, dd = d[:4] + "-" + d[4:6], f"{d[:4]}-{d[4:6]}-{d[6:]}"
    out_dir = OUT_DIR / ym
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{dd}.parquet"
    tmp = str(out) + ".tmp"
    if out.exists():
        old = pd.read_parquet(out)
            # 🔴 `keep="last"`：**新拉的值必须覆盖旧值**（2026-10-02 全项目审查 A3）。
            # 原先用缺省 `keep="first"` 且 `old` 在前 ⇒ 对**已存在的键**是静默 no-op：
            # `--强制日` / `--回溯天数` / `--日期` 这些自称"强制重拉/重跑"的修复入口
            # 实测**修不了任何错值**（pandas 3.0.6：同键 1.0 与 9.9 → 保留 1.0），
            # 而操作者以为已经修好了 —— 错值永久驻留事实层。
            # ⚠️ 与 `复权因子落地.py` 的"防止部分重拉覆盖全量"**语义不同**（那条按日整体
            #    替换，是有意设计），不要一起改。
        df = pd.concat([old, df], ignore_index=True).drop_duplicates(
            subset=["ts_code", "trade_time"], keep="last")
    df.sort_values("trade_time").to_parquet(tmp, index=False, compression="snappy")
    os.replace(tmp, out)
    return len(df)


def main():
    # 🔴 **退役守卫（2026-10-19，缺陷单 DEF-20261019-04 收尾批）**
    #    本脚本是 **tushare 死通道**：官方接口 code=40101、自建代理 code=2002（token 已过期）
    #    ⇒ 一行数据也取不到；且它**不在任何执行链**（`日更机械.py` 步骤表零命中、
    #    `日更编排.md` 零命中 —— 它只在 WRITERS 并发写方表里挂过名，属"幽灵写方"）。
    #    留着它能跑的唯一实际后果 = 被误当成"补 1min 历史"的入口（真通道是 `分钟腾讯日更.py`，
    #    已落原始层 `ashare_minute`）。⇒ 默认拒绝执行（rc=2），与 `财务公告流.py` 的退役守卫同型；
    #    token 恢复后确要按旧口径回溯，加 `--force-legacy`。
    #    ⚠️ 同批已把它从 `日更机械.py::WRITERS` **摘除** —— 退役通道不该持有"阻塞日更"的权力。
    #    ⚠️ `-h/--help` 放行（CLI 契约：--help 必须 rc=0）—— 本脚本没有 `_cli.guard_argv`，
    #       守卫必须自己让路，否则顺手 `--help` 会拿到 rc=2、被误读成"参数写错了"。
    if "--force-legacy" not in sys.argv and not any(x in sys.argv for x in ("-h", "--help")):
        log("bad_args: 本脚本已退役（2026-10-19）—— tushare 凭据双死（40101 / token 已过期）"
            "且不在任何执行链。1min 事实层请用 落地\\分钟腾讯日更.py（已落原始层 ashare_minute）；"
            "确要按旧口径跑，加 --force-legacy")
        return 2
    ap = argparse.ArgumentParser()
    # 🔴 中文旗标是**冻结契约**（`CLI词表.LEGACY_CJK`），英文别名是**纯加法**（`CLI词表.ALIASES`：
    #    `--回溯天数` ⇒ `--back-days`、`--强制日` ⇒ `--force-day`）。本脚本 argparse 直连、
    #    不走 `_cli.guard_argv` ⇒ 别名得自己加；`dest` 显式写死 = 下游 `args.back_days` / `args.强制日` 不变。
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--回溯天数", "--back-days", dest="back_days", type=int, default=0)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--codes-file", type=str, default="",
                    help="只拉清单里的标的(用于失败补拉)")
    ap.add_argument("--强制日", "--force-day", dest="强制日", type=str, default="",
                    help="强制重拉指定交易日(逗号分隔 YYYYMMDD,写时合并去重)")
    args = ap.parse_args()

    days = trade_days()
    if not days:
        log("交易日历为空,退出")
        sys.exit(1)
    missing = missing_days(days, args.back_days)
    if args.强制日:
        for d in args.强制日.split(","):
            d = d.strip()
            if d and d not in missing:
                missing.append(d)
        missing.sort()
    codes = all_codes()
    if args.limit:
        codes = codes[:args.limit]
    if args.codes_file:
        want = {l.strip() for l in open(args.codes_file, encoding="utf-8") if l.strip()}
        codes = [c for c in codes if c in want]
        log(f"补拉模式:指定标的 {len(codes)} 只")

    log(f"事实层覆盖:月文件+日文件;交易日 {len(days)} 天;标的 {len(codes)} 只")
    if not missing:
        log("无缺失交易日,事实层已是最新 ✓")
        return
    if len(missing) > MAX_MISSING:
        log(f"！缺失 {len(missing)} 天(>{MAX_MISSING}),疑似异常,退出人工检查")
        sys.exit(1)
    log(f"缺失 {len(missing)} 个交易日:{missing[:3]}{'…' if len(missing) > 3 else ''}")
    if args.dry_run:
        log("dry-run 结束")
        return

    s = f"{missing[0][:4]}-{missing[0][4:6]}-{missing[0][6:]} 09:00:00"
    e = f"{missing[-1][:4]}-{missing[-1][4:6]}-{missing[-1][6:]} 15:00:00"
    log(f"拉取区间 {s} ~ {e}")

    t0 = time.time()
    by_day, fails = {}, []
    with ThreadPoolExecutor(JOBS) as ex:
        futs = {ex.submit(fetch_code, c, s, e): c for c in codes}
        for k, fut in enumerate(as_completed(futs), 1):
            code = futs[fut]
            df = fut.result()
            if df is None or not len(df):
                if df is None:
                    fails.append(code)
                continue
            df = df[COLS].copy()
            df["trade_time"] = pd.to_datetime(df["trade_time"])
            df["_d"] = df["trade_time"].dt.strftime("%Y%m%d")
            for d, g in df.groupby("_d"):
                by_day.setdefault(d, []).append(g.drop(columns=["_d"]))
            if k % 500 == 0:
                log(f"  拉取 {k}/{len(codes)}  已用 {time.time()-t0:.0f}s")

    log(f"拉取完成:失败 {len(fails)} 只;有数据日 {len(by_day)} 个;耗时 {time.time()-t0:.0f}s")

    written = 0
    for d, frames in sorted(by_day.items()):
        if d not in missing:
            continue
        df = pd.concat(frames, ignore_index=True)
        n = write_day(d, df)
        written += 1
        log(f"  落地 {d}: {n:,} 行")
    log(f"T1 DONE 落地 {written} 个日文件 / 拉取失败 {len(fails)} 只")
    # 🔴 **退出码必须反映失败**（2026-10-02 全项目审查 A8 修）：
    # 原先 `main()` 从不返回非零 —— 有标的拉取失败、甚至**一个日文件都没落地**，
    # 命令也是"成功"。挂进日更序列时失败被静默吞掉，只有翻日志才看得到。
    # 这与同族的 `分钟腾讯日更.py`（`return 1 if fails else 0`）语义**不一致**，
    # 而两者在日更里是同一类步骤，调用方会按同一套假设判成败。
    _rc = 0
    if written == 0 and missing:
        log(f"  ✗ 缺失 {len(missing)} 个交易日，却**一个日文件都没落地** —— 判失败")
        _rc = 1
    elif fails:
        log(f"  ✗ {len(fails)} 只标的拉取失败 —— 判失败（可用 --codes-file 补拉）")
        _rc = 1
    if fails:
        fdir = OUT_DIR / "_fails"
        fdir.mkdir(exist_ok=True)
        for d in missing:
            fp = fdir / f"{d}.txt"
            fp.write_text("\n".join(fails), encoding="utf-8")
        log(f"  失败清单已存: {fdir}\\{missing[-1]}.txt(可用 --codes-file 补拉)")
        log(f"  失败清单: {fails[:10]}{'…' if len(fails) > 10 else ''}")

    # 数据写方钩子：让 backup auto 判断要不要打快照（锚点变了才打）
    notify_backup()
    return _rc


if __name__ == "__main__":
    sys.exit(_LOG.run(main))
