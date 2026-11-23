# -*- coding: utf-8 -*-
"""crypto_boll_ub_4h.py — 布林上轨突破 v1（2026-10-26 起被 v2 取代，保留作对照）

## 指标定义
`ratio = (MA(CLOSE, 20) + 2 * STD(CLOSE, 20)) / close`
ratio ≤ 1 ⇒ 收盘已站上上轨；ratio 越小越超买（**σ 归一，跨标的可比、随波动自适应**）。

## 规则
ratio ≤ ratio_thr 触发买入；信号 = 最近 hold_bars 根内出现过触发 ⇒ 1（时间窗出场，触发会刷新信号）。

## 注意
策略文件在受限命名空间执行 —— 禁止 import；np/pd 已预注入。
signal 取值：1=目标持多 / -1=目标持空 / 0=空仓。
"""
CONFIG = {
    "name": "crypto_boll_ub_4h",
    "market": "crypto",
    "desc": "4h 布林上轨突破买入（ratio=(MA20+2σ)/close ≤ thr）+ 3 根时间窗持有",
    "bars": "crypto:4h",
    "freq": "240min",
    "period": ["20240201", "20261023"],
    "funding": "live",
    "universe": ["crypto:BTCUSDT,ETHUSDT,SOLUSDT,XRPUSDT,TRBUSDT,DOGEUSDT,BCHUSDT,LINKUSDT,AVAXUSDT,LTCUSDT,BNBUSDT,OPUSDT,ADAUSDT,1000SHIBUSDT,INJUSDT,FILUSDT,APEUSDT,DOTUSDT,APTUSDT,RUNEUSDT,DYDXUSDT,COMPUSDT,GALAUSDT,ETCUSDT,CRVUSDT,NEARUSDT,ATOMUSDT,1000LUNCUSDT,XLMUSDT,GMTUSDT,LPTUSDT,MASKUSDT,OGNUSDT,UNIUSDT,AXSUSDT,AAVEUSDT,SANDUSDT,LDOUSDT,SNXUSDT,SUSHIUSDT"],
    "params": {
        "ratio_thr": 0.95, "hold_bars": 3, "weight": 0.08, "leverage": 2.0,
        # 🔴 DEF-20261026-20（2026-10-27）：`sl` 原先只写进一个**引擎不读**的 `stop_loss` 列
        #    ⇒「设了 15% 止损」是假的（sl=0.15/0.01/0.0 三次回测**逐位相同**）。
        #    现在：装饰列已删，`sl>0` 直接拒跑（fail-fast），默认 0.0 与历史读数等价。
        "cap": 8, "sl": 0.0, "trade_start": "2024-02-01",
    },
}

REQUIRES = {"fields": [], "warmup_bars": 0}


def signals(ctx):
    p = CONFIG["params"]
    thr = float(p["ratio_thr"]); hold = int(p["hold_bars"])
    w = float(p["weight"]); lev = float(p["leverage"]); cap = int(p["cap"])
    sl = float(p.get("sl", 0.0)); start = str(p["trade_start"])
    # 🔴 DEF-20261026-20 / DEF-20261027-04 的同族纪律：**引擎不提供止损列**。
    #    原先这里多输出一个 stop_loss 装饰列 ⇒ 全链路无人读（Rust 三引擎零引用、
    #    runner 的 COPY 也在写入侧丢掉它）⇒ 作者以为设了硬止损，实际没有。
    #    现在：① 装饰列已删；② `sl>0` **fail-fast**（宁可不跑，不给"看起来有风控"的读数）。
    #    真要做止损，走 `crypto_boll_ub_4h_v2.py` 的 high/low 状态机（信号 SQL 里判
    #    `close <= entry_px*(1-sl)` 后次根开盘平）或 `manage()`。
    if sl > 0:
        raise ValueError(
            f"本策略不支持 sl={sl}：引擎**不读** stop_loss 列（DEF-20261026-20），"
            f"把它当止损等于风控静默失效（历史 run 全部如此，sl=0.15/0.01/0.0 逐位相同）。"
            f"要止损请在信号 SQL 里写 high/low 状态机（见 crypto_boll_ub_4h_v2）或 manage()。")
    sql = """
    WITH base AS (
      SELECT ts_code, time, close,
             avg(close) OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS ma20,
             stddev_samp(close) OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS sd20
      FROM bars
    ), r AS (
      SELECT ts_code, time, close,
             (ma20 + 2 * sd20) / NULLIF(close, 0) AS ratio
      FROM base WHERE ma20 IS NOT NULL AND sd20 IS NOT NULL
    ), t AS (
      SELECT ts_code, time, close, ratio,
             CASE WHEN ratio <= {thr} THEN 1 ELSE 0 END AS trig
      FROM r
    ), h AS (
      -- 固定持有：最近 hold_bars 根内出现过触发 ⇒ 持有
      SELECT ts_code, time, close, ratio, trig,
             max(trig) OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN {holdm1} PRECEDING AND CURRENT ROW) AS held
      FROM t
    ), k AS (
      SELECT * FROM h WHERE time >= TIMESTAMP '{start}'
    )
    SELECT ts_code, time, CASE WHEN held = 1 THEN 1 ELSE 0 END AS signal,
           {w} AS weight, ratio AS prio, {lev} AS leverage
    FROM k
    ORDER BY time, ts_code
    """.format(thr=thr, holdm1=hold - 1, w=w, lev=lev, start=start)
    return ctx.sql_signal(sql)