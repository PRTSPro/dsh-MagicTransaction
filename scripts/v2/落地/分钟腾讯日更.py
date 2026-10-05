# -*- coding: utf-8 -*-
"""
T1c · 落地_分钟腾讯日更(免费源)
================================
代理到期后的分钟行情增量链路:腾讯 m1(免费 HTTP)→ parquet_v2/1min/<日>.parquet
镜像日切片落地.py 的 schema(ts_code, trade_time, open, high, low, close, vol, amount)。

实测依据(工作区\分钟免费源探测_20260920,600519 9-16 对账 241/241 close 100%):
- 网关 https://proxy.finance.qq.com/ifzqgtimg/appstock/app/kline/mkline(⚠️ 必须 trust_env=False)
- m1 深度 800 根 ≈ 3.3 交易日(容忍漏拉 2~3 天);时间戳与 tushare 同制;北交所不覆盖
- vol 单位=手(×100=股,stk_mins 为股——AGENTS.md 股/手悬案已解);无 amount 字段
  → amount = vol_股 × close(估算口径,与逐笔聚合的 tushare amount 存在尾差)

用法:
    python 分钟腾讯日更.py --dry-run          # 预览缺失交易日
    python 分钟腾讯日更.py                    # 增量:事实层缺失日自动回补(幂等)
    python 分钟腾讯日更.py --验证 20260916    # 重拉指定日与已入库切片逐值比对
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

import os, sys, time, threading, argparse, json
from datetime import datetime
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
import pandas as pd
import requests

for k in ["HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"]:
    os.environ.pop(k, None)

sys.path.insert(0, r"E:\A-data\scripts\v2")
from lakedb import notify_backup                         # noqa: E402
from 交易日历 import load_calendar_or_exit               # noqa: E402

ROOT = Path(r"E:\A-data")
OUT_DIR = ROOT / "parquet_v2" / "1min"
META_DIR = ROOT / "元数据"
GW = "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/kline/mkline"
JOBS = 4
PAUSE = 0.3                      # 礼貌间隔(秒/请求,全局)
COLS = ["ts_code", "trade_time", "open", "high", "low", "close", "vol", "amount"]
_tls = threading.local()
_pace = threading.Lock()
_next = [0.0]


def throttle():
    with _pace:
        now = time.monotonic()
        t = max(now, _next[0])
        _next[0] = t + PAUSE
    if t > now:
        time.sleep(t - now)


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def emit_json(args, ok, data=None, code="", msg=""):
    """机器接口:--json 时末尾输出 envelope schema=1(与 apps 侧逐字段对齐,退出码由调用方定)"""
    if not getattr(args, "json", False):
        return
    env = {"schema": 1, "ok": ok, "command": "分钟腾讯日更"}
    env["data" if ok else "error"] = (
        data if ok else {"code": code, "message": msg}
    )
    print(json.dumps(env, default=str), flush=True)


def session():
    if not hasattr(_tls, "s"):
        s = requests.Session()
        s.trust_env = False               # 绕开 Windows 系统代理(关键)
        s.headers.update({"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/"})
        _tls.s = s
    return _tls.s


def universe():
    """沪深在市标的(排除北交所——腾讯不覆盖;排除退市)"""
    import duckdb
    # 2026-09-28 起:业务层 = ducklake(minute_v2.duckdb 已退役)
    con = duckdb.connect()
    con.execute("LOAD ducklake")
    con.execute("LOAD sqlite")
    con.execute("ATTACH 'ducklake:sqlite:E:/A-data/ducklake/catalog.db' "
                "AS bizck (DATA_PATH 'E:/A-data/ducklake/data', READ_ONLY)")
    rows = con.execute("""
        SELECT ts_code FROM bizck.stock_universe
        WHERE is_delisted = FALSE AND NOT ts_code LIKE '%.BJ'""").fetchall()
    con.close()
    return sorted(r[0] for r in rows)


def trade_days():
    cal = load_calendar_or_exit(cmd="分钟腾讯日更", log=log)   # fail-closed：日历过期即 rejected
    days = sorted(cal[cal["is_open"] == 1]["cal_date"].astype(str).tolist())
    now = datetime.now()
    today = now.strftime("%Y%m%d")
    if now.hour < 15 or (now.hour == 15 and now.minute < 30):
        days = [d for d in days if d < today]
    else:
        days = [d for d in days if d <= today]
    return days


def coverage():
    """与日切片落地一致:月归档 data.parquet=整月覆盖;否则按日文件"""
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


def missing_days(days):
    mc, dh = coverage()
    return [d for d in days if d[:6] not in mc and d not in dh]


def fetch_m1(code, want_days):
    """拉单只 m1 800 根,过滤出目标交易日的条目;返回 [(HHMM, o, h, l, c, vol手)]
    网关偶发空返回(负载均衡节点差异),空结果与异常均重试并换新连接"""
    base = code.split(".")[0]              # 600519.SH → 600519
    pfx = "sh" if base.startswith(("6", "9")) else "sz"
    key = f"{pfx}{base}"
    bars = []
    for attempt in range(4):
        if attempt:                        # 重试换新连接(规避节点粘性)
            try:
                _tls.s.close()
            except Exception:
                pass
            _tls.__dict__.pop("s", None)
            s = session()
        else:
            s = session()
        try:
            throttle()
            r = s.get(GW, params={"param": f"{key},m1,,800"}, timeout=20)
            node = r.json().get("data", {}).get(key, {})
            bars = node.get("m1") or []
            if bars:
                break
            if attempt == 3:
                # 🔴 **空返回必须当失败**（2026-10-02 全项目审查 A1 修的真 bug）。
                #
                # 原先这里 `return []`（空列表），而调用方只在 `rows is None` 时计失败
                # （L271 `if rows is None: fails.append(code)`）⇒ 空返回**不计失败**、
                # 当日 `rc=0`、`coverage()` 又按"日文件存在"判覆盖 ⇒ 该股该日不再进 missing。
                # 腾讯网关单次返回 800 根 ≈ 3.3 日，**过了窗口就只能人工补**，
                # 且 T1 只验文件形态、T3 的 K 线离群对"整票缺失"不产生 GROUP BY 行
                # ⇒ 全链路无告警。
                #
                # 与同函数下方 `except` 分支（L168-170）保持**同一种失败语义**：返回 None。
                log(f"  {code} 空返回 x4(网关异常)")
                return None
            time.sleep(0.5 * (attempt + 1))
        except Exception as e:
            if attempt == 3:
                log(f"  {code} 拉取失败: {str(e)[:100]}")
                return None
            time.sleep(2 * (attempt + 1))
    want = set(want_days)
    out = []
    for b in bars:
        if b[0][:8] in want:
            out.append((b[0], float(b[1]), float(b[3]), float(b[4]),
                        float(b[2]), float(b[5])))
    return out


def to_frame(code, rows):
    """条目 → 标准切片行;vol 手→股;amount=vol_股×close(估算)"""
    recs = []
    for dt, o, h, l, c, v_hand in rows:
        v = v_hand * 100.0
        recs.append((code, pd.Timestamp(dt), o, h, l, c, v, round(v * c, 2)))
    return pd.DataFrame(recs, columns=COLS)


def write_day(d, df):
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
    df.sort_values(["ts_code", "trade_time"]).to_parquet(tmp, index=False,
                                                         compression="snappy")
    os.replace(tmp, out)
    return len(df)


def verify(day) -> bool:
    """重拉指定日与已入库切片逐值比对(close 必须 100%)。

    🔴 **返回布尔并参与退出码**（2026-10-02 全项目审查 A6）：原先只在日志打 `⚠️`，
    `main()` 里 `if args.验证: verify(...); return 0` 恒 rc=0 —— 即使本地无切片、
    腾讯拉取为空、close 对不上，命令也是成功的 ⇒ **这个验收手段形同虚设**，
    挂进门禁也抓不到任何不一致。
    """
    ym, dd = day[:4] + "-" + day[4:6], f"{day[:4]}-{day[4:6]}-{day[6:]}"
    f = OUT_DIR / ym / f"{dd}.parquet"
    if not f.exists():
        log(f"验证日 {day}: 本地无切片,先 --日期 回补")
        return False
    old = pd.read_parquet(f)
    old = old[old["ts_code"] == "600519.SH"]
    rows = fetch_m1("600519.SH", [day])
    if rows is None or not rows:
        log("验证: 腾讯拉取为空")
        return False
    new = to_frame("600519.SH", rows)
    om = old.merge(new, on="trade_time", suffixes=("_old", "_new"))
    c_ok = (om["close_old"] - om["close_new"]).abs().le(1e-6).sum()
    v_ok = ((om["vol_old"] - om["vol_new"]).abs() / om["vol_old"].clip(lower=1)).le(1e-6).sum()
    good = bool(c_ok == len(om) and len(om) == 241)
    log(f"验证 {day}(600519): 对齐 {len(om)} 根, close 一致 {c_ok}/{len(om)}, "
        f"vol 一致 {v_ok}/{len(om)}" + (" ✓" if good else " ⚠️"))
    return good


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--日期", type=str, default="", help="强制回补指定交易日(逗号分隔)")
    ap.add_argument("--验证", type=str, default="", help="与已入库切片逐值比对")
    ap.add_argument("--json", action="store_true", help="机器接口:末尾输出 JSON envelope")
    args = ap.parse_args()

    if args.验证:
        # 判据决定退出码（2026-10-02 审查 A6 修）：原先恒 return 0，
        # 即使"本地无切片 / 腾讯空返回 / close 对不上"也是成功 ⇒ 验证形同虚设。
        _day = args.验证.replace("-", "")
        _good = verify(_day)
        if not _good:
            emit_json(args, False, {"verified": _day}, code="verify_failed",
                      msg=f"验证未通过：{_day}（对齐根数不足 241 或 close 不一致）")
            return 1
        emit_json(args, True, {"verified": _day})
        return 0

    days = trade_days()
    missing = missing_days(days)
    if args.日期:
        for d in args.日期.split(","):
            d = d.strip().replace("-", "")
            if d and d not in missing:
                missing.append(d)
        missing.sort()
    if not missing:
        log("无缺失交易日 ✓")
        emit_json(args, True, {"missing": 0})
        return 0
    log(f"缺失 {len(missing)} 个交易日: {missing}")
    if args.dry_run:
        emit_json(args, True, {"missing_days": missing, "dry_run": True})
        return 0
    if len(missing) > 8:
        log(f"！缺失 {len(missing)} 天 > 8(腾讯深度仅 3.3 日),更早缺口需 TDX 攻坚或代理,退出")
        emit_json(args, False, code="rejected",
                  msg=f"缺失 {len(missing)} 天超过腾讯深度 8 天,需 TDX 攻坚或代理")
        return 1

    codes = universe()
    log(f"沪深在市 {len(codes)} 只,并发 {JOBS} × {PAUSE}s")
    t0 = time.time()
    by_day, fails = {}, []
    with ThreadPoolExecutor(JOBS) as ex:
        futs = {ex.submit(fetch_m1, c, missing): c for c in codes}
        for k, fut in enumerate(as_completed(futs), 1):
            code = futs[fut]
            rows = fut.result()
            if rows is None:
                fails.append(code)
                continue
            for d in missing:
                part = [r for r in rows if r[0][:8] == d]
                if part:
                    by_day.setdefault(d, []).append(to_frame(code, part))
            if k % 500 == 0:
                log(f"  拉取 {k}/{len(codes)}  已用 {time.time()-t0:.0f}s")

    # 🔴 2026-10-05 review ASHARE-PIPE-03：`fails` 只认 `rows is None`，而 fetch 只取最近 800 根
    # （241 根/日 ≈ 3.3 日），守卫阈值却是 8 天 ⇒ 缺 4~8 日时**窗口外的日不落地也不计失败**
    # ⇒ 命令 ok/rc=0、coverage() 又按「日文件存在」判覆盖 ⇒ 该日永久算已覆盖。
    # 现口径：按**实际落地的日集合**判 —— ① missing 里一行都没落下的日计入 unlanded；
    # ② 落下但每只根数中位数 < 200（正常 241）的日计入 short_days；两者都让 rc≠0。
    n_rows = 0
    short_days = []
    for d, frames in sorted(by_day.items()):
        df = pd.concat(frames, ignore_index=True)
        n = write_day(d, df)
        n_rows += n
        cnts = sorted(len(f) for f in frames)
        med = cnts[len(cnts) // 2] if cnts else 0
        if med and med < 200:
            short_days.append((d, med, len(cnts)))
        log(f"  落地 {d}: {n:,} 行 / {len(frames)} 只（根数中位 {med}）")
    unlanded = [d for d in missing if not by_day.get(d)]
    log(f"完成:落地 {len(by_day)} 日 / 失败 {len(fails)} 只 / 耗时 {time.time()-t0:.0f}s")
    if fails:
        log(f"  失败(前 10): {fails[:10]}")
    if unlanded:
        log(f"  ⚠️ 未落地的缺失日 {len(unlanded)} 个（窗口外/源无数据）: {unlanded[:10]}")
    if short_days:
        log(f"  ⚠️ 根数偏少的日子 {short_days[:5]}（<200 根/只 ⇒ 多半只补到窗口内的部分日）")
    # 数据写方钩子：让 backup auto 判断要不要打快照（锚点变了才打）
    notify_backup()
    bad = bool(fails or unlanded or short_days)
    emit_json(args, not bad, {
        "landed_days": len(by_day), "rows": n_rows,
        "failed_codes": len(fails), "unlanded_days": unlanded,
        "short_days": short_days, "elapsed_s": round(time.time() - t0),
    }, code="partial_fail",
        msg=(f"{len(fails)} 只拉取失败(前 10: {fails[:10]})"
             + (f"；未落地缺失日 {len(unlanded)} 个: {unlanded[:5]}" if unlanded else "")
             + (f"；根数偏少日 {short_days[:3]}" if short_days else "")))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
