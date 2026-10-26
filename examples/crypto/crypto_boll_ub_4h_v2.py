# -*- coding: utf-8 -*-
"""crypto_boll_ub_4h_v2.py — 布林上轨突破 v2（定稿 2026-10-26；由 v1 优化而来）

口径（相对 v1 的三处改动，全部可用 params 开关）：
1. 出场从「固定时间窗」改成「MA20 破位 / 唐奇安追踪（近 trail_n 根最高收盘回撤 trail）/ 时间窗」三选一或组合。
   → 关键：三个出场条件都是**无状态**的（只依赖当前与历史 bar），因此可用 last_entry/last_exit 的
     游程技巧精确表达，不引入递归状态机。
2. regime 闸门 br_thr：只有池宽度（当日 close>自 MA50 的符号占比）≥ br_thr 才**开新仓**（不影响平仓）。
3. 量能过滤 volx：触发根成交额 ≥ volx × 过去 vol_lb 根均值。

参数一律在 CONFIG["params"]，用 --params 覆盖；未知键会被 loader 拒绝（防拼错静默失效）。
## 定稿默认（= 全窗最优档，台账见 报告/回测/crypto_boll_ub_4h_v2/NOTES.md）
ratio_thr 0.95 / hold_bars 4 / exit_hold 1 / exit_ma20 1 / volx 3.0 / br_thr 0.2 / weight 0.10 / leverage 2.0
全窗 2024-02-01~2026-10-23（40 只池，引擎口径，run 20261026_154919）：+70.50% / 年化 +21.64% / 夏普 1.338 / MDD −11.87% / 197 笔 / 资金费 −12,357 / 强平 0
对照 v1（+50.58% / 夏普 0.999 / MDD −12.53% / 243 笔）。

⚠️ 与 v1 的**行为差异**（务必知道）：v1 的出场是「最近 hold 根内有触发就继续持有」（趋势中会被不断刷新 ⇒ 长持），
v2 的 exit_hold 是「从**进场那根**起数满 hold_bars 根」，不再被后续触发刷新 ⇒ 同样 hold_bars 下 v2 更短持。
⇒ 用 --params 把 v1 复现成 v2 时 hold_bars 不能直接照抄（v1 hold3 ≈ v2 hold3 + 触发刷新）。
"""
CONFIG = {
    "name": "crypto_boll_ub_4h_v2",
    "market": "crypto",
    "desc": "4h 布林上轨突破 v2：时间窗(4根)+MA20 出场 / 池宽度闸门 / 量能过滤",
    "bars": "crypto:4h",
    "freq": "240min",
    "period": ["20240201", "20261023"],
    "funding": "live",
    "universe": ["crypto:BTCUSDT,ETHUSDT,SOLUSDT,XRPUSDT,TRBUSDT,DOGEUSDT,BCHUSDT,LINKUSDT,AVAXUSDT,LTCUSDT,BNBUSDT,OPUSDT,ADAUSDT,1000SHIBUSDT,INJUSDT,FILUSDT,APEUSDT,DOTUSDT,APTUSDT,RUNEUSDT,DYDXUSDT,COMPUSDT,GALAUSDT,ETCUSDT,CRVUSDT,NEARUSDT,ATOMUSDT,1000LUNCUSDT,XLMUSDT,GMTUSDT,LPTUSDT,MASKUSDT,OGNUSDT,UNIUSDT,AXSUSDT,AAVEUSDT,SANDUSDT,LDOUSDT,SNXUSDT,SUSHIUSDT"],
    "params": {
        "band_w": 20, "band_k": 2.0, "ratio_thr": 0.95,
        "exit_ma20": 1,          # 1 = 收盘跌破 MA(band_w) 平仓
        "exit_trail": 0,         # 1 = 近 trail_n 根最高收盘回撤 trail 平仓（实测有害，默认关）
        "trail": 0.08, "trail_n": 30,
        "exit_hold": 1,          # 1 = 时间出场：持有满 hold_bars 根强制平
        "hold_bars": 4,
        "min_hold": 1,
        "sl": 0.0,               # >0 = 相对入场价硬止损（默认关）
        "volx": 3.0, "vol_lb": 60,
        "br_thr": 0.2,
        "weight": 0.10, "leverage": 2.0,
        "trade_start": "2024-02-01",
        "bars_warmup_bars": 60,
    },
}

REQUIRES = {"fields": [], "warmup_bars": 0}


def signals(ctx):
    p = CONFIG["params"]
    w = int(p["band_w"]); k = float(p["band_k"]); thr = float(p["ratio_thr"])
    e_ma = int(p["exit_ma20"]); e_tr = int(p["exit_trail"]); trail = float(p["trail"]); tn = int(p["trail_n"])
    e_hold = int(p["exit_hold"]); hold = int(p["hold_bars"]); min_hold = int(p["min_hold"])
    sl = float(p["sl"]); volx = float(p["volx"]); vl = int(p["vol_lb"]); br = float(p["br_thr"])
    wgt = float(p["weight"]); lev = float(p["leverage"]); start = str(p["trade_start"])

    sql = """
    WITH base AS (
      SELECT ts_code, time, open, high, low, close, amount,
             avg(close)         OVER wb  AS ma_b,
             stddev_samp(close) OVER wb  AS sd_b,
             avg(close)         OVER w50 AS ma50,
             avg(amount)        OVER w60 AS amt_lb,
             max(close)         OVER wt  AS hi_n
      FROM bars
      WINDOW wb  AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN {wm1} PRECEDING AND CURRENT ROW),
             w50 AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 49 PRECEDING AND CURRENT ROW),
             w60 AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN {vlm1} PRECEDING AND CURRENT ROW),
             wt  AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN {tnm1} PRECEDING AND CURRENT ROW)
    ), mk AS (
      SELECT *, avg(CASE WHEN ma50 IS NOT NULL AND close > ma50 THEN 1.0 ELSE 0.0 END)
                   OVER (PARTITION BY time) AS breadth
      FROM base
    ), sg AS (
      SELECT *, CASE WHEN ma_b IS NOT NULL AND sd_b IS NOT NULL AND close > 0
                      AND (ma_b + {k} * sd_b) / close <= {thr}
                      AND ({volx} <= 0 OR amt_lb IS NULL OR amount >= {volx} * amt_lb)
                 THEN 1 ELSE 0 END AS trig
      FROM mk
    ), en AS (
      SELECT *, CASE WHEN trig = 1
                      AND coalesce(lag(trig) OVER (PARTITION BY ts_code ORDER BY time), 0) = 0
                      AND ({br} <= 0 OR breadth >= {br})
                 THEN 1 ELSE 0 END AS entry,
               row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn,
               lead(open)     OVER (PARTITION BY ts_code ORDER BY time) AS next_open
      FROM sg
    ), st AS (
      SELECT *,
             max(CASE WHEN entry = 1 THEN rn   END) OVER wrun AS last_entry_rn,
             max(CASE WHEN entry = 1 THEN time END) OVER wrun AS last_entry_t
      FROM en
      WINDOW wrun AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
    ), px AS (
      SELECT s.*, e.next_open AS entry_px
      FROM st s LEFT JOIN en e ON e.ts_code = s.ts_code AND e.rn = s.last_entry_rn
    ), ex AS (
      SELECT *,
             CASE WHEN last_entry_rn IS NOT NULL
                   AND rn > last_entry_rn + {mh} - 1
                   AND (   ({e_ma} = 1 AND ma_b IS NOT NULL AND close < ma_b)
                        OR ({e_tr} = 1 AND hi_n IS NOT NULL AND close <= hi_n * (1 - {trail}))
                        OR ({e_hd} = 1 AND (rn - last_entry_rn) >= {hold})
                        OR ({sl} > 0 AND entry_px IS NOT NULL AND close <= entry_px * (1 - {sl})) )
                  THEN time END AS exit_t
      FROM px
    ), lst AS (
      SELECT *,
             max(exit_t) OVER wprev AS last_exit
      FROM ex
      WINDOW wprev AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING)
    ), kk AS (
      SELECT * FROM lst WHERE time >= TIMESTAMP '{start}'
    )
    SELECT ts_code, time,
           CASE WHEN last_entry_t IS NOT NULL
                 AND time >= last_entry_t
                 AND (last_exit IS NULL OR last_entry_t > last_exit)
                THEN 1 ELSE 0 END AS signal,
           {wgt} AS weight,
           (ma_b + {k} * sd_b) / NULLIF(close, 0) AS prio,
           {lev} AS leverage, 0.0 AS stop_loss
    FROM kk
    ORDER BY time, ts_code
    """.format(wm1=w-1, vlm1=vl-1, tnm1=tn-1, k=k, thr=thr, volx=volx, br=br, mh=min_hold,
               e_ma=e_ma, e_tr=e_tr, e_hd=e_hold, trail=trail, sl=sl, hold=hold,
               start=start, wgt=wgt, lev=lev)
    return ctx.sql_signal(sql)
