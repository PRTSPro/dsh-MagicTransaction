# -*- coding: utf-8 -*-
"""
尾部增量补拉
==============
用途: 主拉取器存在「交易日池在启动时冻结」的设计限制 —— 一轮运行期间不刷新交易日历，
      因此运行区间之后新增的交易日必然缺失，且一轮跑得越久缺口越大。

本脚本按【逐只读取自身数据上限】的方式补齐尾部缺口，天然处理异质缺口：
      max(trade_time) 为 09-14 的补 09-15 起；
      max(trade_time) 为 09-11 的补 09-14 起；
      已是最新的跳过。

特点:
  · 幂等可重入 —— 每次运行重算各只上限，补过的自动跳过；中断后重跑安全
  · 只读 footer 统计取上限 —— 3648 个文件仅需约 3 秒（0.8ms/个），不扫数据页
  · 合并式写入 —— 读原文件 + 新段 concat + 去重 + 原子重写（非覆盖式，不丢历史）
  · 临时文件用 `.parquet.tmp` 结尾 —— 刻意避开 `*.parquet` 通配符，防止被查询误读
  · 全局段级并发 —— 与主拉取器同款调度（--workers = 在途请求数）

用法:
    python 尾部增量补拉.py --dry-run          # 只预览，不拉取
    python 尾部增量补拉.py                    # 正式补拉
    python 尾部增量补拉.py --workers 8 --stocks-in-flight 4
    python 尾部增量补拉.py --回溯天数 1        # 额外重拉最后 1 天(防当日数据不完整)
    python 尾部增量补拉.py --limit 20          # 试跑
    python 尾部增量补拉.py --codes 000001.SZ
"""
import os, sys, gc, json, time, argparse, threading
from datetime import datetime
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
import pandas as pd

for k in ["HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"]:
    os.environ.pop(k, None)

TOKEN = "***REMOVED_SECRET***"
URL = "https://t.xiaodefa.top/"

ROOT = Path(r"F:\A-data")
PARQUET_DIR = ROOT / "parquet" / "1min"
STATE_DIR = ROOT / "_state"
META_DIR = ROOT / "元数据"

DAYS_PER_CALL = 31
SLEEP = 0.02
MAX_RETRY = 3
WORKERS = 8
STOCKS_IN_FLIGHT = 4
HEARTBEAT_SEC = 60
MEM_SOFT_MB = 2500
MEM_HARD_MB = 6000

COLS = ["ts_code", "trade_time", "open", "high", "low", "close", "vol", "amount"]

LOG_PATH = STATE_DIR / "run_tailfill.log"
REPORT_PATH = STATE_DIR / "tailfill_report.json"

_log_lock = threading.Lock()
_tls = threading.local()


def log(msg):
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    with _log_lock:
        try:
            print(line, flush=True)
        except Exception:
            pass
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")


def rss_mb():
    try:
        import psutil
        return psutil.Process(os.getpid()).memory_info().rss / 1024 / 1024
    except Exception:
        return -1.0


def get_pro():
    """每线程复用一个 pro 实例"""
    if not hasattr(_tls, "pro"):
        import tushare as ts
        p = ts.pro_api(TOKEN)
        p._DataApi__http_url = URL
        _tls.pro = p
    return _tls.pro


def load_trade_days(back_days):
    """
    返回 (交易日列表, cutoff 日)。
    cutoff 规则: 若当前时间早于当日 15:30, 则最新完整交易日 = cutoff 的前一交易日,
                 避免把当日未走完的分钟数据当作完整日。
    back_days: 额外向前回溯的交易日数(用于重拉尾部若干日)。
    """
    cal_path = META_DIR / "交易日历.csv"
    cal = pd.read_csv(cal_path, dtype={"cal_date": str})
    days = sorted(cal[cal["is_open"] == 1]["cal_date"].astype(str).tolist())

    now = datetime.now()
    today = now.strftime("%Y%m%d")
    if now.hour < 15 or (now.hour == 15 and now.minute < 30):
        days = [d for d in days if d < today]        # 未收盘, 当日不算
    else:
        days = [d for d in days if d <= today]

    if not days:
        return [], None
    cutoff = days[-1]
    if back_days > 0 and len(days) > back_days:
        days = days[:-back_days]                     # 砍掉最后 N 天 -> 它们会被重新拉取
    return days, cutoff


def scan_max_dates(codes_filter=None):
    """
    只读 parquet footer 统计, 返回 {code: 该文件 trade_time 的上限(datetime)}
    不读数据页 -> 3648 文件约 3 秒
    """
    import pyarrow.parquet as pq
    import glob as _glob
    files = sorted(_glob.glob(str(PARQUET_DIR / "?????????.parquet")))
    out, errs = {}, []
    for f in files:
        code = os.path.basename(f)[:-8].replace("_", ".")
        if codes_filter and code not in codes_filter:
            continue
        try:
            pf = pq.ParquetFile(f)
            md = pf.metadata
            if md.num_row_groups == 0:
                out[code] = None
                pf.close()
                continue
            st = md.row_group(md.num_row_groups - 1).column(1).statistics
            out[code] = st.max if st is not None else None
            pf.close()
        except Exception as e:
            errs.append((code, f"{type(e).__name__}: {str(e)[:80]}"))
            out[code] = None
    return out, errs


def seg_bounds(seg):
    return (f"{seg[0][:4]}-{seg[0][4:6]}-{seg[0][6:]} 09:00:00",
            f"{seg[-1][:4]}-{seg[-1][4:6]}-{seg[-1][6:]} 15:00:00")


def fetch_seg(ts_code, s, e):
    pro = get_pro()
    got, last_err, calls = None, "", 0
    for attempt in range(MAX_RETRY):
        try:
            d = pro.stk_mins(ts_code=ts_code, freq="1min", start_date=s, end_date=e)
            calls += 1
            got = d
            break
        except Exception as ex:
            calls += 1
            last_err = str(ex)[:110]
            if "频率" in last_err or "超限" in last_err:
                time.sleep(4 * (attempt + 1))
            else:
                time.sleep(1.5 * (attempt + 1))
    time.sleep(SLEEP)
    if got is None or not len(got):
        return None, calls, (last_err or "空")
    return got, calls, ""


def normalize(df):
    for c in COLS:
        if c not in df.columns:
            df[c] = None
    df = df[COLS].copy()
    df["trade_time"] = pd.to_datetime(df["trade_time"])
    return df


def merge_and_write(code, new_frames):
    """
    读原文件 -> 与新段合并 -> 去重排序 -> 原子重写。
    返回 (状态, 原行数, 新行数, 新增行数, 错误)
    """
    out = PARQUET_DIR / f"{code.replace('.', '_')}.parquet"
    if not out.exists():
        return ("缺原文件", 0, 0, 0, f"{out.name} 不存在")
    try:
        old = pd.read_parquet(out)
        n_old = len(old)
    except Exception as ex:
        return ("读失败", 0, 0, 0, f"读原文件失败: {str(ex)[:80]}")

    if not new_frames:
        del old
        return ("无新数据", n_old, n_old, 0, "")

    try:
        new = pd.concat(new_frames, ignore_index=True)
        del new_frames
        new = normalize(new)
        old = normalize(old)
        merged = pd.concat([old, new], ignore_index=True)
        del old, new
        merged = merged.drop_duplicates(subset=["ts_code", "trade_time"]).sort_values("trade_time")
        n_new = len(merged)
    except Exception as ex:
        return ("合并失败", n_old, 0, 0, f"合并失败: {str(ex)[:80]}")

    # 原子落盘: 临时文件刻意不用 .parquet 结尾, 避开 *.parquet 通配符
    tmp = str(out) + ".tmp"
    try:
        merged.to_parquet(tmp, index=False, compression="snappy")
        os.replace(tmp, out)
    except Exception as ex:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        return ("写盘失败", n_old, 0, 0, f"写盘失败: {str(ex)[:80]}")
    finally:
        del merged
        gc.collect()

    return ("成功", n_old, n_new, n_new - n_old, "")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=WORKERS,
                    help="同时在途请求数(实测服务端上限=8)")
    ap.add_argument("--stocks-in-flight", type=int, default=STOCKS_IN_FLIGHT)
    ap.add_argument("--回溯天数", dest="back_days", type=int, default=0,
                    help="额外向前回溯 N 个交易日重拉(默认 0)")
    ap.add_argument("--dry-run", action="store_true", help="只预览待补清单, 不拉取")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--codes", type=str, default="")
    args = ap.parse_args()

    t_start = time.time()
    log("=" * 100)
    log("尾部增量补拉")
    log("=" * 100)

    codes_filter = None
    if args.codes:
        codes_filter = set(x.strip().upper() for x in args.codes.split(",") if x.strip())

    days, cutoff = load_trade_days(args.back_days)
    if not days:
        log("交易日池为空, 终止")
        return
    log(f"交易日池 {len(days)} 天 ({days[0]} ~ {days[-1]}) | cutoff {cutoff} | 回溯 {args.back_days} 天")

    # ---- 扫描各只数据上限 ----
    t0 = time.perf_counter()
    maxd, scan_errs = scan_max_dates(codes_filter)
    log(f"扫描 {len(maxd)} 个 parquet footer 耗时 {time.perf_counter()-t0:.2f}s | 扫描异常 {len(scan_errs)}")
    for c, e in scan_errs[:10]:
        log(f"  !! {c} {e}")

    # ---- 退市日映射: 退市日之后不可能有数据, 拉取终点须封顶到退市日 ----
    #     (否则退市股会从其数据上限一路请求到 cutoff, 全部返回空, 纯浪费并发容量)
    stk_meta = pd.read_csv(META_DIR / "全量标的_含退市.csv", dtype=str)
    delist_map = dict(zip(stk_meta["ts_code"], stk_meta["delist_date"].fillna("")))

    # ---- 构造待补清单 ----
    plans = []          # [(code, [seg,...], max_date_str)]
    skipped_ok = 0
    n_capped = 0
    for code, mx in sorted(maxd.items()):
        if mx is None:
            log(f"  ?? {code} 无 trade_time 统计, 跳过(需人工检查)")
            continue
        mx_day = mx.strftime("%Y%m%d") if hasattr(mx, "strftime") else str(mx)[:10].replace("-", "")
        end_cap = cutoff
        dl = delist_map.get(code, "")
        if dl and dl < end_cap:
            end_cap = dl
            n_capped += 1
        todo_days = [d for d in days if d > mx_day and d <= end_cap]
        if not todo_days:
            skipped_ok += 1
            continue
        segs = [todo_days[i:i + DAYS_PER_CALL] for i in range(0, len(todo_days), DAYS_PER_CALL)]
        plans.append((code, segs, f"{mx_day[:4]}-{mx_day[4:6]}-{mx_day[6:]}"))

    log(f"无需补拉 {skipped_ok} 只 | 待补拉 {len(plans)} 只 | 拉取终点封顶到退市日 {n_capped} 只")

    if not plans:
        log("无待补拉标的, 结束")
        return

    # 缺口天数分布
    from collections import Counter
    dist = Counter(sum(1 for s in segs for _ in s) for _, segs, _ in plans)
    log("缺口交易日数分布: " + "  ".join(f"{k}天:{v}只" for k, v in sorted(dist.items())))

    if args.limit:
        plans = plans[:args.limit]
        log(f"--limit 生效, 本次只处理 {len(plans)} 只")

    total_stocks = len(plans)
    total_segs = sum(len(s) for _, s, _ in plans)

    if args.dry_run:
        log("")
        log("[dry-run] 前 15 只待补明细:")
        for code, segs, mx in plans[:15]:
            flat = [d for s in segs for d in s]
            log(f"    {code}  上限 {mx}  需补 {len(flat)} 天: {flat[0]} ~ {flat[-1]}")
        log("")
        log(f"[dry-run] 合计 {total_stocks} 只 / {total_segs} 段, 未执行任何拉取")
        return

    # ---- 段级全局并发 + 合并落盘 ----
    log("-" * 100)
    log(f"开始补拉: {total_stocks} 只 / {total_segs} 段 | 在途请求 {args.workers} | RSS {rss_mb():.0f}MB")
    log("-" * 100)

    frames_by_code = {}
    inflight = {}
    pi = 0
    end_iter = False
    n_done = n_ok = n_fail = n_nodata = 0
    rows_added = 0
    results = {}
    t_last_save = time.time()

    ex = ThreadPoolExecutor(max_workers=args.workers)
    futs = {}
    try:
        while True:
            while (not end_iter) and len(inflight) < args.stocks_in_flight:
                if pi >= total_stocks:
                    end_iter = True
                    break
                code, segs, mx = plans[pi]
                pi += 1
                inflight[code] = {"segs": len(segs), "err": "", "mx": mx}
                frames_by_code[code] = []
                for sg in segs:
                    s, e = seg_bounds(sg)
                    futs[ex.submit(fetch_seg, code, s, e)] = code

            if not futs:
                break

            done_set, _ = wait(set(futs.keys()), timeout=HEARTBEAT_SEC,
                               return_when=FIRST_COMPLETED)
            if not done_set:
                log(f"    ~ 心跳: 待补 {total_stocks} 只, 已完成 {n_done}/{total_stocks}, "
                    f"在途股票 {len(inflight)}, 在途请求 {len(futs)}, "
                    f"RSS {rss_mb():.0f}MB, 已耗时 {time.time()-t_start:.0f}s")
                continue

            for fut in done_set:
                code = futs.pop(fut)
                try:
                    df, calls, e = fut.result()
                except Exception as ex_:
                    df, calls, e = None, 0, f"{type(ex_).__name__}: {str(ex_)[:100]}"
                finally:
                    del fut

                st = inflight.get(code)
                if st is None:
                    if df is not None:
                        del df
                    continue
                if df is not None:
                    frames_by_code[code].append(df)
                elif e:
                    st["err"] = e
                st["segs"] -= 1
                del df

                if st["segs"] <= 0:
                    status, n_old, n_new, added, err = merge_and_write(
                        code, frames_by_code.pop(code, []))
                    n_done += 1
                    results[code] = {"status": status, "上限": st["mx"],
                                     "原行数": n_old, "新行数": n_new, "新增": added,
                                     "错误": err}
                    if status == "成功":
                        n_ok += 1
                        rows_added += added
                        log(f"  [{n_done}/{total_stocks}] {code}  {n_old:,} -> {n_new:,} 行 "
                            f"(+{added:,}, 原上限 {st['mx']})")
                    elif status == "无新数据":
                        n_nodata += 1
                        log(f"  [{n_done}/{total_stocks}] {code}  无新数据 (原上限 {st['mx']})")
                    else:
                        n_fail += 1
                        log(f"  [{n_done}/{total_stocks}] {code}  [{status}] {err}")
                    inflight.pop(code, None)

            cur = rss_mb()
            if cur > 0 and cur > MEM_HARD_MB:
                log(f"  !! RSS {cur:.0f}MB 超硬阈值 {MEM_HARD_MB}MB, 强制回收")
                gc.collect()
                time.sleep(3)

            if n_done and (time.time() - t_last_save) >= 60:
                with open(REPORT_PATH, "w", encoding="utf-8") as f:
                    json.dump({"完成": n_done, "总数": total_stocks, "明细": results},
                              f, ensure_ascii=False)
                t_last_save = time.time()
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
        frames_by_code.clear()
        inflight.clear()
        gc.collect()

    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        json.dump({"完成": n_done, "总数": total_stocks, "明细": results},
                  f, ensure_ascii=False)

    el = time.time() - t_start
    log("=" * 100)
    log(f"本轮完成: 成功 {n_ok} / 无新数据 {n_nodata} / 失败 {n_fail} | 新增 {rows_added:,} 行")
    log(f"耗时 {el/60:.1f} 分钟 | 末 RSS {rss_mb():.0f}MB | 报告 {REPORT_PATH}")
    log("=" * 100)


if __name__ == "__main__":
    main()
