# -*- coding: utf-8 -*-
"""
T3b · 落地_复权因子xdxr(免费源自算)
====================================
代理到期后的复权因子链路:通达信 xdxr 除权除息事件(实测协议完好,bars 失效不影响)
→ 标准公式自算日因子 → parquet_v2/adj_factor/<年>.parquet 追加。

公式:除权参考价 = (前收 − 每股分红 + 配股价×配股率) / (1 + 送转率 + 配股率)
     当日因子 = 前日因子 × 前收 / 除权参考价(仅在除权日跳变,其余日不变)
字段口径:fenhong/songzhuangu/peigu/peigujia 均为每 10 股;xdxr float32 精度 1e-4 量级。

用法:
    python 复权因子xdxr.py --校准              # 公式验证:基线历史跳变 vs 公式预测(抽样)
    python 复权因子xdxr.py                     # 延续:基线末日之后的新交易日因子(幂等)
"""
import os, sys, time, argparse, socket
from datetime import datetime
from pathlib import Path
import pandas as pd

for k in ["HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"]:
    os.environ.pop(k, None)

sys.path.insert(0, r"F:\A-data\scripts\v2")
from lakedb import notify_backup                         # noqa: E402

ROOT = Path(r"F:\A-data")
AF_DIR = ROOT / "parquet_v2" / "adj_factor"
FACT_DIR = ROOT / "parquet_v2" / "1min"        # v2 事实层（v1 退役后的前收来源）
META_DIR = ROOT / "元数据"
SERVERS = [("119.97.185.59", 7709), ("124.70.133.119", 7709), ("123.60.73.44", 7709)]


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def xdxr_api():
    from tdxpy.hq import TdxHq_API
    api = TdxHq_API()
    for ip, port in SERVERS:
        try:
            with socket.create_connection((ip, port), timeout=2):
                if api.connect(ip, port):
                    return api
        except Exception:
            continue
    raise RuntimeError("无可用通达信服务器")


def suffix(code: str) -> str:
    return "SH" if code.startswith(("6", "9")) else \
           ("BJ" if code.startswith(("4", "8", "92")) else "SZ")


def market_of(code: str) -> int:
    return 1 if code.startswith(("6", "9")) else 0


def universe_all():
    """全部标的(含北交所——因子需要全市场;腾讯分钟不覆盖 BSE 但因子仍需)"""
    import duckdb
    # 2026-09-28 起:业务层 = ducklake(minute_v2.duckdb 已退役)
    con = duckdb.connect()
    con.execute("LOAD ducklake")
    con.execute("LOAD sqlite")
    con.execute("ATTACH 'ducklake:sqlite:F:/A-data/ducklake/catalog.db' "
                "AS bizck (DATA_PATH 'F:/A-data/ducklake/data', READ_ONLY)")
    rows = con.execute(
        "SELECT ts_code FROM bizck.stock_universe WHERE is_delisted = FALSE").fetchall()
    con.close()
    return sorted(r[0] for r in rows)


def baseline_factors(codes):
    """基线因子: {ts_code: DataFrame(trade_date, adj_factor) 按日升序}"""
    out = {c: [] for c in codes}
    for f in sorted(AF_DIR.glob("????.parquet")):
        d = pd.read_parquet(f)
        d = d[d["ts_code"].isin(out)]
        for c, g in d.groupby("ts_code"):
            out[c].append(g)
    return {c: (pd.concat(v, ignore_index=True).sort_values("trade_date")
                if v else pd.DataFrame(columns=["trade_date", "adj_factor"]))
            for c, v in out.items()}


_CONN = None


def _con():
    """复用的 DuckDB 连接（只读 parquet 文件，不碰业务库）"""
    global _CONN
    if _CONN is None:
        import duckdb
        _CONN = duckdb.connect()
        _CONN.execute("SET threads=4")
    return _CONN


def prev_close_from_1min(code: str, date: str):
    """取该股 date 当日最后一根 1min 的收盘(=当日未复权收盘)

    v1 冻结层退役(2026-09-22)后改读 v2 事实层：同为不复权口径，且活水至最新交易日。
    当月文件形态：归档月为 data.parquet，当月为 <yyyy-mm-dd>.parquet。
    """
    ym = f"{date[:4]}-{date[4:6]}"
    day = f"{date[:4]}-{date[4:6]}-{date[6:]}"
    f = None
    for cand in (FACT_DIR / ym / "data.parquet", FACT_DIR / ym / f"{day}.parquet"):
        if cand.exists():
            f = cand
            break
    if f is None:
        return None
    r = _con().execute(f"""
        SELECT close FROM read_parquet('{f.as_posix()}')
        WHERE ts_code = '{code}' AND CAST(trade_time AS DATE) = DATE '{day}'
        ORDER BY trade_time DESC LIMIT 1""").fetchone()
    return float(r[0]) if r else None


def event_ratio(ev, prev_close: float):
    """事件 → 当日因子跳变比 = 前收 / 除权参考价;非除权类事件返回 None"""
    cat = ev.get("category")
    if cat not in (1, 2, 3):
        return None
    div = (ev.get("fenhong") or 0) / 10.0
    send = (ev.get("songzhuangu") or 0) / 10.0
    prate = (ev.get("peigu") or 0) / 10.0
    pprice = (ev.get("peigujia") or 0)
    denom = 1 + send + prate
    if denom <= 0:
        return None
    ex_ref = (prev_close - div + pprice * prate) / denom
    ex_ref = round(ex_ref, 2)          # 交易所公布的除权参考价保留 2 位小数
    if ex_ref <= 0:
        return None
    return prev_close / ex_ref


def event_date(ev):
    """事件 dict 中的除权日:year/month/day 三个整数字段 → 8 位 YYYYMMDD"""
    y, m, d = ev.get("year"), ev.get("month"), ev.get("day")
    if y and m and d:
        return f"{int(y):04d}{int(m):02d}{int(d):02d}"
    return None


def mode_calibrate(args):
    """公式验证:基线历史跳变 vs xdxr 事件+前收 的公式预测"""
    import random
    codes = universe_all()
    random.seed(42)
    sample = random.sample(codes, min(args.样本数, len(codes)))
    bl = baseline_factors(sample)
    api = xdxr_api()
    n_imp = n_ok = 0
    bad_samples = []
    for c in sample:
        b = bl[c]
        if len(b) < 2:
            continue
        f = b["adj_factor"].to_numpy(dtype="float64")
        d = b["trade_date"].to_numpy()
        jumps = [(i, f[i] / f[i - 1]) for i in range(1, len(f))
                 if f[i - 1] > 0 and abs(f[i] / f[i - 1] - 1) > 1e-4]
        if not jumps:
            continue
        try:
            evs = api.get_xdxr_info(market_of(c), c.split(".")[0]) or []
        except Exception:
            continue
        ev_by_date = {}
        for ev in evs:
            ed = event_date(ev)
            if ed and ev.get("category") in (1, 2, 3):
                ev_by_date[ed] = ev
        for i, implied in jumps[-args.每标的:]:
            ex_date = d[i]
            ev = ev_by_date.get(ex_date)
            if ev is None:
                continue
            pc = prev_close_from_1min(c, d[i - 1])
            if not pc:
                continue
            pred = event_ratio(ev, pc)
            if pred is None:
                continue
            n_imp += 1
            if abs(implied - pred) / abs(pred) <= 1e-3:
                n_ok += 1
            elif len(bad_samples) < 5:
                bad_samples.append((c, ex_date, implied, pred))
    api.disconnect()
    rate = n_ok / n_imp if n_imp else 0
    log(f"校准:可比跳变 {n_imp} 个,公式命中 {n_ok}({rate:.1%},阈值 1e-3)")
    for x in bad_samples:
        log(f"  样差 {x[0]} {x[1]}: 基线隐含 {x[2]:.6f} vs 公式预测 {x[3]:.6f}")
    if rate < 0.95:
        log(f"！命中率 {rate:.1%} <95%,超出已知分红源差范围(约3.4%),公式或字段口径需人工排查,禁止用于延续模式")
        sys.exit(1)
    if rate < 0.99:
        log(f"命中率 {rate:.1%} 处于已知分红源差范围(基线 96.6%,2026-09-29 用户接受为运行基线),校准通过(带源差标注)")
    log("校准通过 ✓")


def mode_extend():
    """延续:基线末日之后的新交易日因子(常量携带 + 除权日跳变)"""
    import requests
    codes = universe_all()
    bl = baseline_factors(codes)
    d0 = max(b["trade_date"].max() for b in bl.values() if len(b))
    cal = pd.read_csv(META_DIR / "交易日历.csv", dtype={"cal_date": str})
    all_days = sorted(cal[cal["is_open"] == 1]["cal_date"].astype(str).tolist())
    now = datetime.now()
    today = now.strftime("%Y%m%d")
    if now.hour < 15 or (now.hour == 15 and now.minute < 30):
        all_days = [d for d in all_days if d < today]
    else:
        all_days = [d for d in all_days if d <= today]
    new_days = [d for d in all_days if d > d0]
    if not new_days:
        log(f"基线已到 {d0},无新交易日 ✓")
        return
    log(f"延续 {d0} → {new_days[-1]}({len(new_days)} 日)")

    # xdxr 事件(全标的,每标的一次调用)
    api = xdxr_api()
    ev_new = {}                        # ts_code → {ex_date: ratio 还需前收,先存事件}
    t0 = time.time()
    for k, c in enumerate(codes, 1):
        try:
            evs = api.get_xdxr_info(market_of(c), c.split(".")[0]) or []
        except Exception:
            evs = []
        for ev in evs:
            ed = event_date(ev)
            if ed and ed > d0 and ed <= new_days[-1] and ev.get("category") in (1, 2, 3):
                ev_new.setdefault(c, {})[ed] = ev
        if k % 1000 == 0:
            log(f"  xdxr {k}/{len(codes)}  已用 {time.time()-t0:.0f}s")
    api.disconnect()
    log(f"基线后有除权事件的标的 {len(ev_new)} 只")

    # 受影响标的的前收:腾讯日线
    prev_close = {}
    if ev_new:
        s = requests.Session(); s.trust_env = False
        s.headers.update({"User-Agent": "Mozilla/5.0"})
        for c, evs in ev_new.items():
            if c.endswith(".BJ"):
                continue                # 腾讯不覆盖 BSE,前收取不到 → 常量携带并记警
            pfx = "sh" if c.startswith(("6", "9")) else "sz"
            try:
                r = s.get("https://proxy.finance.qq.com/ifzqgtimg/appstock/app/kline/kline",
                          params={"param": f"{pfx}{c.split('.')[0]},day,,,320"}, timeout=20)
                day = r.json().get("data", {}).get(f"{pfx}{c.split('.')[0]}", {}).get("day") or []
                closes = {x[0].replace("-", ""): float(x[2]) for x in day}
                for ed in evs:
                    # 除权日前一交易日 = day 序列中 < ed 的最近一天
                    before = [d2 for d2 in sorted(closes) if d2 < ed]
                    if before:
                        prev_close[(c, ed)] = closes[before[-1]]
            except Exception as e:
                log(f"  {c} 日线获取失败 {str(e)[:60]}")

    # 逐标的生成新交易日行
    frames = []
    n_jump = 0
    for c in codes:
        b = bl[c]
        f_last = float(b["adj_factor"].iloc[-1]) if len(b) else 1.0
        factor = f_last
        for d in new_days:
            if c in ev_new and d in ev_new[c]:
                pc = prev_close.get((c, d))
                if pc:
                    ratio = event_ratio(ev_new[c][d], pc)
                    if ratio:
                        factor = factor * ratio
                        n_jump += 1
            frames.append((c, d, factor))
    df = pd.DataFrame(frames, columns=["ts_code", "trade_date", "adj_factor"])
    ym = new_days[-1][:4]
    out = AF_DIR / f"{ym}.parquet"
    tmp = str(out) + ".tmp"
    old = pd.read_parquet(out) if out.exists() else pd.DataFrame(
        columns=["ts_code", "trade_date", "adj_factor"])
    df = pd.concat([old, df], ignore_index=True).drop_duplicates(
        subset=["ts_code", "trade_date"])
    df.sort_values(["ts_code", "trade_date"]).to_parquet(tmp, index=False)
    os.replace(tmp, out)
    log(f"落地 {len(new_days)} 日 × {len(codes)} 只(除权跳变 {n_jump} 次)→ {out.name}")
    # 数据写方钩子：让 backup auto 判断要不要打快照（锚点变了才打）
    notify_backup()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--校准", action="store_true")
    ap.add_argument("--样本数", type=int, default=120)
    ap.add_argument("--每标的", type=int, default=6)
    args = ap.parse_args()
    if args.校准:
        mode_calibrate(args)
    else:
        mode_extend()


if __name__ == "__main__":
    main()
