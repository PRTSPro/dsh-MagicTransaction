# -*- coding: utf-8 -*-
"""
tushare 1min 历史分钟数据拉取器 (段级全局并发版)
==========================================================
与旧版(股票级并发)的区别:
  旧版: 8 线程 = 8 只股票并行, 每只内部 139 段【串行】
        → 单只 22 分钟, 吞吐被卡在 8/22 = 0.36 只/分 (且尾巴效应实际 0.28)
  新版: 全局线程池, 任务单位 = (股票, 段)
        → 同一只股票的多个段并发在途, 单只耗时 = 139/N × 单段延迟
        → 消除「8 只一起出、其余空等」的尾巴效应

⚠️ 关键: --workers 表示【同时在途的请求数】, 不是并发股票数!
   实测服务端并发上限 = 8 (16/24 无收益, 32 触发限流), 故默认 8。

内存治理(继承旧版):
  1. 分段提交任务      —— 每轮只提交有限个 (stock,seg) 任务
  2. future 及时出队   —— pop + del, 避免 Future 持有返回 DataFrame
  3. 每线程复用 pro    —— threading.local 避免反复建 Session
  4. 显式 del + gc     —— 每轮 gc.collect()
  5. 内存水位监控      —— 软/硬阈值

其余特性:
  · 断点续传  · 失败重试(指数退避)  · 分段≤31交易日  · 原子落盘

落地: F:\\A-data\\parquet\\1min\\<ts_code>.parquet

用法:
    python pull_1min.py                    # 全量
    python pull_1min.py --workers 8        # 在途请求数
    python pull_1min.py --stocks-in-flight 4   # 同时在途的股票数(内存控制)
    python pull_1min.py --limit 20         # 试跑
    python pull_1min.py --codes 000001.SZ,600519.SH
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
FLOOR = "20090101"
SLEEP = 0.02
MAX_RETRY = 3
WORKERS = 8            # 在途请求数(服务端并发上限)
STOCKS_IN_FLIGHT = 4   # 同时在途的股票数(控制内存: 每只在途股票会累积其已完成段)
HEARTBEAT_SEC = 60
MEM_SOFT_MB = 2500
MEM_HARD_MB = 6000

COLS = ["ts_code", "trade_time", "open", "high", "low", "close", "vol", "amount"]

for d in (PARQUET_DIR, STATE_DIR, META_DIR):
    d.mkdir(parents=True, exist_ok=True)

LOG_PATH = STATE_DIR / "run.log"
PROGRESS_PATH = STATE_DIR / "progress.json"
FAILED_PATH = STATE_DIR / "failed.json"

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


def load_json(p, default):
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return default
    return default


def save_json(p, obj):
    tmp = str(p) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, p)


def get_pro():
    if not hasattr(_tls, "pro"):
        import tushare as ts
        p = ts.pro_api(TOKEN)
        p._DataApi__http_url = URL
        _tls.pro = p
    return _tls.pro


def seg_bounds(seg):
    s = f"{seg[0][:4]}-{seg[0][4:6]}-{seg[0][6:]} 09:00:00"
    e = f"{seg[-1][:4]}-{seg[-1][4:6]}-{seg[-1][6:]} 15:00:00"
    return s, e


def fetch_seg(ts_code, s, e):
    """拉取单个段. 返回 (df|None, calls, err). 调用方负责释放 df"""
    pro = get_pro()
    got = None
    last_err = ""
    calls = 0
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


def finalize_stock(code, frames):
    """合并该股票所有段 -> 规范化 DataFrame"""
    if not frames:
        return None
    df = pd.concat(frames, ignore_index=True)
    del frames
    for c in COLS:
        if c not in df.columns:
            df[c] = None
    df = df[COLS].copy()
    df["trade_time"] = pd.to_datetime(df["trade_time"])
    df = df.drop_duplicates(subset=["ts_code", "trade_time"]).sort_values("trade_time")
    return df.reset_index(drop=True)


def wait_stock_ready(code, st, frames_by_code):
    """拼装并落盘一只股票. 返回 (ok:bool, rows:int, err:str)"""
    frames = frames_by_code.pop(code, None)
    if not frames:
        return False, 0, st.get("err", "无数据")
    try:
        df = finalize_stock(code, frames)
    except Exception as ex:
        return False, 0, f"合并失败: {str(ex)[:100]}"
    if df is None or not len(df):
        df = None
        del df
        return False, 0, "无数据"
    out = PARQUET_DIR / f"{code.replace('.', '_')}.parquet"
    try:
        df.to_parquet(str(out) + ".tmp.parquet", index=False, compression="snappy")
        os.replace(str(out) + ".tmp.parquet", out)
    except Exception as exw:
        df = None
        del df
        return False, 0, f"写盘失败: {str(exw)[:100]}"
    n = len(df)
    df = None
    del df
    return True, n, ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=WORKERS,
                    help="同时在途的请求数(服务端并发上限, 实测最优=8)")
    ap.add_argument("--stocks-in-flight", type=int, default=STOCKS_IN_FLIGHT,
                    help="同时在途的股票数(内存控制)")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--codes", type=str, default="")
    args = ap.parse_args()

    stk_path = META_DIR / "全量标的_含退市.csv"
    cal_path = META_DIR / "交易日历.csv"
    if not stk_path.exists() or not cal_path.exists():
        log("缺少元数据, 终止")
        return

    stk = pd.read_csv(stk_path, dtype={"list_date": str, "delist_date": str})
    stk["list_date"] = stk["list_date"].fillna("").astype(str)
    cal = pd.read_csv(cal_path, dtype={"cal_date": str})
    trade_days = sorted(cal[cal["is_open"] == 1]["cal_date"].astype(str).tolist())
    trade_days = [d for d in trade_days if d <= datetime.now().strftime("%Y%m%d")]
    log(f"交易日池: {len(trade_days)} 天 ({trade_days[0]} ~ {trade_days[-1]})")

    if args.codes:
        want = set(x.strip().upper() for x in args.codes.split(",") if x.strip())
        stk = stk[stk["ts_code"].str.upper().isin(want)]

    progress = load_json(PROGRESS_PATH, {"done": []})
    failed = load_json(FAILED_PATH, {})
    done = set(progress.get("done", []))

    todo = stk[~stk["ts_code"].isin(done)].copy()
    todo["_has"] = todo["ts_code"].apply(
        lambda c: (PARQUET_DIR / f"{c.replace('.', '_')}.parquet").exists())
    already = todo[todo["_has"]]
    if len(already):
        done.update(already["ts_code"].tolist())
        todo = todo[~todo["_has"]]
    todo = todo.drop(columns=["_has"])
    if args.limit:
        todo = todo.head(args.limit)
    todo = todo.drop_duplicates(subset=["ts_code"])

    log("=" * 100)
    log(f"标的 {len(stk)} | 已完成 {len(done)} | 待拉 {len(todo)} | "
        f"在途请求 {args.workers} | 在途股票 {args.stocks_in_flight} | 初始RSS {rss_mb():.0f}MB")
    log("=" * 100)

    # ---- 构建 (股票 -> 段列表) ----
    plans = []   # [(code, [seg,...])]
    for r in todo.itertuples(index=False):
        ld = max(str(r.list_date), FLOOR)
        days = [d for d in trade_days if d >= ld]
        if not days:
            failed[r.ts_code] = "无交易日"
            done.add(r.ts_code)
            continue
        segs = [days[i:i + DAYS_PER_CALL] for i in range(0, len(days), DAYS_PER_CALL)]
        plans.append((r.ts_code, segs))

    total = len(plans)
    if total == 0:
        log("无待拉标的")
        progress["done"] = sorted(done)
        save_json(PROGRESS_PATH, progress)
        return

    t_start = time.time()
    ok = err = total_rows = n_done = 0
    t_last_save = time.time()

    # ---- 段级全局并发调度 ----
    # inflight: code -> {"segs":剩余段数, "err":...}
    # frames_by_code: code -> [df,...]
    frames_by_code = {}
    inflight = {}
    pi = 0                      # plans 游标
    plan_iter_done = False

    ex = ThreadPoolExecutor(max_workers=args.workers)
    futs = {}                   # future -> (code,)
    try:
        while True:
            # --- 补充在途股票 ---
            while (not plan_iter_done) and len(inflight) < args.stocks_in_flight:
                if pi >= total:
                    plan_iter_done = True
                    break
                code, segs = plans[pi]
                pi += 1
                inflight[code] = {"segs": len(segs), "err": ""}
                frames_by_code.setdefault(code, [])
                for sg in segs:
                    s, e = seg_bounds(sg)
                    futs[ex.submit(fetch_seg, code, s, e)] = code

            if not futs:
                # 所有股票都处理完了
                break

            done_set, _ = wait(set(futs.keys()), timeout=HEARTBEAT_SEC,
                               return_when=FIRST_COMPLETED)
            if not done_set:
                log(f"    ~ 心跳: 待拉 {total} 只, 已完成 {n_done}/{total}, "
                    f"在途股票 {len(inflight)}, 在途请求 {len(futs)}, "
                    f"RSS {rss_mb():.0f}MB, 已耗时 {time.time()-t_start:.0f}s")
                continue

            for fut in done_set:
                code = futs.pop(fut)          # 立即出队
                try:
                    df, calls, e = fut.result()
                except Exception as ex_:
                    df, calls, e = None, 0, f"{type(ex_).__name__}: {str(ex_)[:100]}"
                finally:
                    del fut

                st = inflight.get(code)
                if st is None:
                    if df is not None:
                        df = None
                        del df
                    continue

                if df is not None:
                    frames_by_code[code].append(df)
                elif e:
                    st["err"] = e
                st["segs"] -= 1
                df = None
                del df

                # --- 该股票全部段完成 -> 落盘 ---
                if st["segs"] <= 0:
                    good, rows, msg = wait_stock_ready(code, st, frames_by_code)
                    n_done += 1
                    if good:
                        ok += 1
                        total_rows += rows
                        done.add(code)
                        failed.pop(code, None)
                        log(f"  [{n_done}/{total}] {code} {rows:>9,} 行")
                    else:
                        err += 1
                        failed[code] = msg
                        done.add(code)
                        log(f"  [{n_done}/{total}] {code} 失败: {str(msg)[:80]}")
                    inflight.pop(code, None)

            # --- 内存水位 ---
            cur = rss_mb()
            if cur > 0 and cur > MEM_HARD_MB:
                log(f"  !! RSS {cur:.0f}MB 超硬阈值 {MEM_HARD_MB}MB, 强制回收")
                gc.collect()
                time.sleep(3)

            # --- 定期落进度(按时间, 避免 n_done 跳号漏存) ---
            if n_done and (time.time() - t_last_save) >= 60:
                progress["done"] = sorted(done)
                save_json(PROGRESS_PATH, progress)
                save_json(FAILED_PATH, failed)
                t_last_save = time.time()

    finally:
        ex.shutdown(wait=False, cancel_futures=True)
        frames_by_code.clear()
        inflight.clear()
        gc.collect()

    progress["done"] = sorted(done)
    save_json(PROGRESS_PATH, progress)
    save_json(FAILED_PATH, failed)

    el = time.time() - t_start
    rate = n_done / el * 60 if el > 0 else 0
    log("=" * 100)
    log(f"本轮完成: 成功 {ok} / 失败 {err}, 新增 {total_rows:,} 行, "
        f"耗时 {el/3600:.2f} 小时, 吞吐 {rate:.3f} 只/分, 末RSS {rss_mb():.0f}MB")
    log(f"累计完成 {len(done)} / {len(stk)} 只")
    if rate > 0:
        log(f"剩余 {total - n_done} 只 -> ETA {(total-n_done)/rate/60:.1f} 小时")
    log("=" * 100)


if __name__ == "__main__":
    main()
