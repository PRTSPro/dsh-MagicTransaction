# -*- coding: utf-8 -*-
"""ETF 日更（拉取职责，Python 允许）—— 腾讯 fqkline 日线 → E:/A-data/parquet_v2/etf

用法：
  python ETF日更.py --days 30                # 每只票回看 30 个自然日（默认）
  python ETF日更.py --since 2026-09-01       # 指定起点
  python ETF日更.py --codes 510880.SH,159928.SZ
  python ETF日更.py --workers 8 --pause 0.2  # 并发与礼貌间隔
  python ETF日更.py --dry-run | --json

口径（与 CHESHI 迁移层对齐，均已实测）：
  · 价格 = 腾讯 bfq（不复权）→ open/high/low/close_raw（行序 [日, 开, 收, 高, 低, 量手]，实测 O/C/H/L）
  · vol  = 腾讯「手」× 100 = 股（与已迁数据对拍：量比 1.0000，价格逐位一致）
  · amount = close_raw × vol —— 腾讯日线无成交额；已迁数据 amount/(close×vol) 中位 0.9990 ⇒ 同口径估算
  · *_adj = *_raw × adj_factor，因子沿用该标的现有数据的最后一个值（缺省 1.0）
  · 覆盖写：同 (ts_code, trade_date) 以本次拉取为准（用于修正源侧坏尾行，如 2026-09-17 那批）
  · 原子落盘：先写 <年>.parquet.tmp 再 os.replace；写后 notify_backup()
"""
import argparse, os, sys, time, threading, json, pathlib
from concurrent.futures import ThreadPoolExecutor, as_completed

for _k in ["HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"]:
    os.environ.pop(_k, None)

import duckdb, requests

sys.path.insert(0, r"E:\A-data\scripts\v2")
from lakedb import notify_backup                                            # noqa: E402

GW = "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/fqkline/get"
BASE = pathlib.Path(r"E:\A-data\parquet_v2\etf")
DAY = BASE / "etf_day"
BASIC = BASE / "etf_basic.parquet"
TMP = BASE / "_tmp"
_lock = threading.Lock()
_last = [0.0]
PAUSE = [0.2]
_tls = threading.local()


def sess():
    if not hasattr(_tls, "s"):
        s = requests.Session()
        s.trust_env = False
        s.headers.update({"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/"})
        _tls.s = s
    return _tls.s


def throttle():
    with _lock:
        wait = PAUSE[0] - (time.time() - _last[0])
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.time()


def fetch(ts_code, start, end, count=800, retries=3):
    base = ts_code.split(".")[0]
    pfx = "sh" if base[0] in "569" else "sz"
    key = pfx + base
    last_err = ""
    for i in range(retries):
        try:
            throttle()
            r = sess().get(GW, params={"param": f"{key},day,{start},{end},{count},bfq"}, timeout=20)
            node = (r.json().get("data") or {}).get(key) or {}
            return node.get("day") or []
        except Exception as e:                                              # noqa: BLE001
            last_err = f"{type(e).__name__}: {e}"
            time.sleep(0.5 * (i + 1))
    raise RuntimeError(last_err or "取数失败")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=30, help="回看自然日数（--since 优先）")
    ap.add_argument("--since", default=None, help="起始日 YYYY-MM-DD")
    ap.add_argument("--codes", default=None, help="逗号分隔 ts_code；缺省=etf_basic 全量")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--pause", type=float, default=0.2, help="全局礼貌间隔（秒/请求）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    PAUSE[0] = a.pause

    if not BASIC.exists():
        print(f"缺名录：{BASIC}", file=sys.stderr)
        return 2
    con = duckdb.connect()
    if a.codes:
        codes = [c.strip() for c in a.codes.split(",") if c.strip()]
    else:
        codes = [r[0] for r in con.execute(
            f"SELECT ts_code FROM read_parquet('{BASIC.as_posix()}') ORDER BY 1").fetchall()]
    have = {r[0]: str(r[1]) for r in con.execute(
        f"SELECT ts_code, max(trade_date) FROM read_parquet('{(DAY / '*.parquet').as_posix()}') GROUP BY 1").fetchall()}
    fac = {r[0]: float(r[1]) for r in con.execute(f"""
        SELECT ts_code, arg_max(adj_factor, trade_date) FROM read_parquet('{(DAY / '*.parquet').as_posix()}') GROUP BY 1""").fetchall()}
    end = time.strftime("%Y-%m-%d")
    start = a.since or time.strftime("%Y-%m-%d", time.localtime(time.time() - a.days * 86400))
    print(f"标的 {len(codes)} 只 | 窗口 {start} ~ {end} | 并发 {a.workers} | 间隔 {a.pause}s | 预计 {len(codes) * a.pause / 60:.1f} 分钟")

    rows, fails = [], []
    with ThreadPoolExecutor(a.workers) as ex:
        futs = {ex.submit(fetch, c, start, end): c for c in codes}
        for i, f in enumerate(as_completed(futs), 1):
            code = futs[f]
            try:
                bars = f.result()
            except Exception as e:                                          # noqa: BLE001
                fails.append((code, str(e)[:80]))
                continue
            k = fac.get(code, 1.0)
            for b in bars:
                d, o, c_, h, l, v = b[0], float(b[1]), float(b[2]), float(b[3]), float(b[4]), float(b[5])
                if not (o > 0 and c_ > 0 and h > 0 and l > 0) or h < l:
                    continue
                vol = int(round(v * 100))
                amt = round(c_ * vol, 2)
                rows.append((code, d, o, h, l, c_, k, round(o * k, 4), round(h * k, 4), round(l * k, 4),
                             round(c_ * k, 4), vol, amt, None, 1, "tx_bfq"))
            if i % 250 == 0:
                print(f"  ...{i}/{len(codes)}  行 {len(rows)}  失败 {len(fails)}", flush=True)

    if not rows:
        print("无新增行（全部失败或源为空）", file=sys.stderr)
        return 1
    import pandas as pd
    COLS = ["ts_code", "trade_date", "open_raw", "high_raw", "low_raw", "close_raw", "adj_factor",
            "open_adj", "high_adj", "low_adj", "close_adj", "vol", "amount", "pct_chg", "trade_status", "amount_unit"]
    df = pd.DataFrame(rows, columns=COLS)
    df["trade_date"] = pd.to_datetime(df["trade_date"]).dt.date
    con.register("new_df", df)
    con.execute("CREATE OR REPLACE TEMP TABLE new AS SELECT * FROM new_df")
    con.unregister("new_df")
    n_new = con.execute("SELECT count(*) FROM new").fetchone()[0]
    print(f"拉取到 {n_new:,} 行 | 失败标的 {len(fails)}")
    if a.dry_run:
        print("--dry-run：不写盘")
        return 0

    TMP.mkdir(parents=True, exist_ok=True)
    years = [r[0] for r in con.execute("SELECT DISTINCT year(CAST(trade_date AS DATE)) FROM new ORDER BY 1").fetchall()]
    added = replaced = 0
    for y in years:
        f = DAY / f"{y}.parquet"
        if not f.exists():
            print(f"  跳过 {y}（年文件不存在，缺历史基座）", file=sys.stderr)
            continue
        con.execute(f"CREATE OR REPLACE TEMP VIEW old AS SELECT * FROM read_parquet('{f.as_posix()}')")
        n_old = con.execute("SELECT count(*) FROM old").fetchone()[0]
        con.execute(f"CREATE OR REPLACE TEMP VIEW ny AS SELECT ts_code, CAST(trade_date AS DATE) AS trade_date, open_raw, high_raw, low_raw, close_raw, adj_factor, open_adj, high_adj, low_adj, close_adj, vol, amount, pct_chg, trade_status, amount_unit FROM new WHERE year(CAST(trade_date AS DATE)) = {y}")
        rep = con.execute("SELECT count(*) FROM ny n JOIN old o USING (ts_code, trade_date)").fetchone()[0]
        con.execute(f"""COPY (
            SELECT ts_code, CAST(trade_date AS DATE) AS trade_date, open_raw, high_raw, low_raw, close_raw, adj_factor,
                   open_adj, high_adj, low_adj, close_adj, vol, amount, pct_chg, trade_status, amount_unit
            FROM (SELECT * FROM old WHERE (ts_code, trade_date) NOT IN (SELECT ts_code, trade_date FROM ny)
                  UNION ALL BY NAME SELECT * FROM ny)
            ORDER BY ts_code, trade_date) TO '{(TMP / f'{y}.parquet').as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)""")
        n_out = con.execute(f"SELECT count(*) FROM read_parquet('{(TMP / f'{y}.parquet').as_posix()}')").fetchone()[0]
        os.replace(TMP / f"{y}.parquet", f)
        added += n_out - n_old + rep
        replaced += rep
        print(f"  {y}: 旧 {n_old:,} → 新 {n_out:,}（新增 {n_out - n_old + rep:,} / 覆盖 {rep:,}）")
    notify_backup()
    last = con.execute(f"SELECT max(trade_date) FROM read_parquet('{(DAY / '*.parquet').as_posix()}')").fetchone()[0]
    print(f"完成：新增 {added:,} 行 / 覆盖 {replaced:,} 行 | 事实层最新日 {last} | 失败标的 {len(fails)}")
    if fails:
        print("失败样例：", fails[:5])
    return 0


if __name__ == "__main__":
    sys.exit(main())
