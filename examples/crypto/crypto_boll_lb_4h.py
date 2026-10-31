# -*- coding: utf-8 -*-
"""crypto_boll_lb_4h.py — 布林下轨指标（老板 2026-10-26 提出的口径）

## 指标定义
`ratio = (MA(CLOSE, 20) - 2 * STD(CLOSE, 20)) / close`
ratio ≥ 1 ⇒ 收盘已跌破下轨；ratio 越大越超卖（**σ 归一，跨标的可比、随波动自适应**）。

## 规则
ratio ≥ ratio_thr 触发买入；**收盘回到 MA20 上方即平仓**（`last_trig > last_back` 游程状态机），
出场规则才是这条策略的 alpha 来源（固定持有 6 根实测 −34.5%，见 NOTES §4）。

⚠️ `hold_bars` 目前是**死参数**：`trig_win` 算出来后没有参与 `held` 判定（`held` 只比 last_trig/last_back），
改它不改变信号（2026-10-27 复核）。保留它是为了和 v2/文档列对齐，别再拿它调参。

## 注意
策略文件在受限命名空间执行 —— 禁止 import；np/pd 已预注入。
signal 取值：1=目标持多 / -1=目标持空 / 0=空仓。
"""
CONFIG = {
    "name": "crypto_boll_lb_4h",
    "market": "crypto",
    "desc": "4h 布林下轨超卖买入 + 回 MA20 出场",
    "bars": "crypto:4h",
    "freq": "240min",
    "period": ["20240201", "20261023"],
    "funding": "live",
    "universe": ["crypto:BTCUSDT,ETHUSDT,SOLUSDT,XRPUSDT,TRBUSDT,DOGEUSDT,BCHUSDT,LINKUSDT,AVAXUSDT,LTCUSDT,BNBUSDT,OPUSDT,ADAUSDT,1000SHIBUSDT,INJUSDT,FILUSDT,APEUSDT,DOTUSDT,APTUSDT,RUNEUSDT,DYDXUSDT,COMPUSDT,GALAUSDT,ETCUSDT,CRVUSDT,NEARUSDT,ATOMUSDT,1000LUNCUSDT,XLMUSDT,GMTUSDT,LPTUSDT,MASKUSDT,OGNUSDT,UNIUSDT,AXSUSDT,AAVEUSDT,SANDUSDT,LDOUSDT,SNXUSDT,SUSHIUSDT"],
    "params": {
        # 🔴 2026-10-31 老板定口径：默认把分配资金打满（保证金 100%）。
        #    本策略 lev=2.0 ⇒ 名义 = 保证金 × 2；cap=8 槽 ⇒ 每槽保证金 = 1/8 = 0.125 权益。
        #    旧值 0.08 是"名义/权益"，×8 只 = 0.64 名义 = 0.32 保证金（只用三成资金）。
        # 2026-10-31 实测（4h 全窗 2024-02~2026-10）：
        #   weight 0.25（保证金 100%）→ 夏普 1.551 / MDD 26.8% / 年化 80.7% / alpha +62.2%
        #   weight 0.125（保证金 50%）→ 夏普 1.583 / MDD 25.0% / 年化 82.3%（略优，但不符合"打满"口径）
        "ratio_thr": 1.05, "hold_bars": 3, "weight": 0.25, "leverage": 2.0,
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
    # 🔴 DEF-20261026-20：**引擎不提供止损列**，原先那个 stop_loss 装饰列无人读（已删）。
    #    装饰列已删；`sl>0` 现在 fail-fast，不再给出"看起来有风控"的读数。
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
             (ma20 - 2 * sd20) / NULLIF(close, 0) AS ratio
      FROM base WHERE ma20 IS NOT NULL AND sd20 IS NOT NULL
    ), t AS (
      SELECT ts_code, time, close, ratio, ma20,
             CASE WHEN ratio >= {thr} THEN 1 ELSE 0 END AS trig
      FROM r JOIN (SELECT ts_code AS s2, time AS t2, avg(close) OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS ma20
                   FROM bars) mm ON mm.s2 = r.ts_code AND mm.t2 = r.time
      WHERE 1 = 1
    ), h AS (
      -- 状态机：跌破下轨 → 持有；回到 MA20 上方 → 平仓（另设最大持有根数兜底）
      SELECT ts_code, time, close, ratio, trig,
             max(trig) OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN {holdm1} PRECEDING AND CURRENT ROW) AS trig_win,
             CASE WHEN close >= ma20 THEN 1 ELSE 0 END AS back_above
      FROM t
    ), st AS (
      -- 用「最近一次回到 MA20 上方」与「最近一次触发」的相对位置判断持仓状态
      SELECT *,
             max(CASE WHEN trig = 1 THEN time END) OVER (PARTITION BY ts_code ORDER BY time
                 ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS last_trig,
             max(CASE WHEN back_above = 1 THEN time END) OVER (PARTITION BY ts_code ORDER BY time
                 ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS last_back
      FROM h
    ), k AS (
      SELECT *, (last_trig IS NOT NULL AND (last_back IS NULL OR last_trig > last_back)) AS held
      FROM st WHERE time >= TIMESTAMP '{start}'
    )
    SELECT ts_code, time, CASE WHEN held THEN 1 ELSE 0 END AS signal,
           {w} AS weight, ratio AS prio, {lev} AS leverage
    FROM k
    ORDER BY time, ts_code
    """.format(thr=thr, holdm1=hold - 1, w=w, lev=lev, start=start)
    return ctx.sql_signal(sql)