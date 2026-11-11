# -*- coding: utf-8 -*-
"""crypto_panic_4h.py — 4 小时级「单根暴跌买入」短周期补充策略

## 来源（2026-10-25 短周期筛选，引擎真实路径口径）
40 只池、2024-02~2026-10：单根 4h 跌 ≥8% ⇒ 下一根开盘买、持 3 根（12h）净 +4.34%（n=691，0.69/日）；
3 根累计跌 ≥12% ⇒ 持 4 根（16h）净 +3.10%（n=914，0.92/日）。1h 级全部不达标（最优 +0.68%）。
"""
CONFIG = {
    "name": "crypto_panic_4h",
    "market": "crypto",
    "desc": "4h 单根暴跌 + 可选 3 根连跌 ⇒ 下一根开盘买、持 hold_bars 根（12~16h）",
    "bars": "crypto:4h",
    "freq": "240min",
    "period": ["20240201", "20261023"],
    "funding": "live",
    # 🔴 2026-11-02 老板令「改信号结构」轮：**引入资金费（杠杆拥挤度）**。
    #    因子检验（`工作区\magicr4b腿分析_20261102\_funding_ic2.py`，2131 个 panic 触发事件，
    #    资金费取触发时刻**之前**的 as-of 值）：
    #      funding_3d 五分位 → 事件均收益 / 胜率
    #        **Q1 最低 +1.97% / 60.9%** ｜ Q2 +2.87% / 69.7% ｜ Q3 +3.73% / 68.3%
    #        ｜ Q4 +2.97% / 67.8% ｜ Q5 最高 +2.93% / 62.4%
    #      Spearman = +0.018（**远弱于 lb 的 −0.124**）
    #    ⇒ 唯一可用的事实：**极端负费率（空头拥挤）时抄底最差**（1.97% / 60.9% vs 全体 2.89% / 65.8%）。
    #    上限就说清：这只是"弱信号"，不是 lb 那种强区分度。
    "crypto_columns": ["funding_3d", "funding_n"],
    "universe": ["crypto:BTCUSDT,ETHUSDT,SOLUSDT,XRPUSDT,TRBUSDT,DOGEUSDT,BCHUSDT,LINKUSDT,AVAXUSDT,LTCUSDT,BNBUSDT,OPUSDT,ADAUSDT,1000SHIBUSDT,INJUSDT,FILUSDT,APEUSDT,DOTUSDT,APTUSDT,RUNEUSDT,DYDXUSDT,COMPUSDT,GALAUSDT,ETCUSDT,CRVUSDT,NEARUSDT,ATOMUSDT,1000LUNCUSDT,XLMUSDT,GMTUSDT,LPTUSDT,MASKUSDT,OGNUSDT,UNIUSDT,AXSUSDT,AAVEUSDT,SANDUSDT,LDOUSDT,SNXUSDT,SUSHIUSDT"],
    "params": {
        "drop_thr": 0.08, "drop3_thr": 0.12, "use3b": 1, "hold_bars": 3, "volr_min": 0.0,
        "weight": 0.06, "leverage": 2.0, "cap": 10, "trade_start": "2024-02-01",
        "vol_size": 1, "vol_ref": 0.04, "vol_lo": 0.5, "vol_hi": 2.0,
        # 🔴 2026-11-02：**空头拥挤闸**——触发前 3 日资金费之和须 >= 本值。
        #    ⚠️ **实测无效，默认关闭，别再用**（保留代码是为了把这个否证留档）。
        #    组合层实测（r4b 口径，20240201~20261101，其余条件全同）：
        #      闸关        ⇒ 245.47% / MDD −25.95% / 夏普 2.550   ← 注册版
        #      >= 0.000    ⇒ 239.87% / −27.00% / 2.528
        #      >= 0.002    ⇒ 219.65% / −27.00% / 2.439
        #      >= 0.004    ⇒ 205.14% / −27.00% / 2.352
        #    ⇒ 每一档**收益更低、MDD 还更深**。
        #    为什么单事件检验看着有效（Q1 均收益 1.97% / 胜率 60.9% vs 全体 2.89% / 65.8%）
        #    但组合层无效：panic 的贡献来自**信号数量**，砍掉 20% 样本后
        #    剩下的槽位被别的腿占用，结构反而更集中（MDD −25.95% → −27.00%）。
        #    🔴 这是本项目第 3 次验证同一条规律：**单事件 IC ≠ 组合层有效**（前两次：lb 趋势过滤、均值-方差权重）。
        "funding_min": -9.0,
    },
}

REQUIRES = {"fields": [], "warmup_bars": 0}


def signals(ctx):
    p = CONFIG["params"]
    start = str(p["trade_start"])
    d1 = float(p["drop_thr"]); d3 = float(p["drop3_thr"]); u3 = int(p.get("use3b", 0))
    hold = int(p["hold_bars"]); cap = int(p["cap"])
    w0 = float(p["weight"]); lev = float(p["leverage"])
    vs = int(p.get("vol_size", 0))
    vref = float(p.get("vol_ref", 0.04)); vlo = float(p.get("vol_lo", 0.5)); vhi = float(p.get("vol_hi", 2.0))
    vs_expr = ("LEAST({hi}, GREATEST({lo}, {ref} / NULLIF(sig,0)))".format(hi=vhi, lo=vlo, ref=vref)
               if vs else "1.0")
    cond3 = ("OR (r3 <= -{d3})".format(d3=d3) if u3 else "")
    fmin = float(p.get("funding_min", -9.0))
    # 空头拥挤闸：**关闭时 SQL 完全不引用 `funding_3d`**（否则实盘数据面无此列 ⇒ 编译期就炸，
    # 连"关掉闸"都部署不了。判据：`远端实盘.py deploy-strategy --file ...` 能过闸门）
    fgate = fmin > -9.0
    fsel = ", funding_3d" if fgate else ""
    fcond = ("AND (funding_3d IS NULL OR funding_3d >= {fm})".format(fm=fmin) if fgate else "")
    sql = """
    WITH RECURSIVE b AS (
      SELECT ts_code, time, open, high, low, close, vol{fsel},
             row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn
      FROM bars
    ), y AS (
      SELECT ts_code, time, close, rn, vol{fsel},
             close/lag(close,1) OVER (PARTITION BY ts_code ORDER BY time) - 1 AS r1,
             close/lag(close,3) OVER (PARTITION BY ts_code ORDER BY time) - 1 AS r3
      FROM b
    ), x AS (
      SELECT ts_code, time, close, rn, r1, r3{fsel},
             stddev_samp(r1) OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 59 PRECEDING AND CURRENT ROW) AS sig,
             vol/avg(vol) OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN 29 PRECEDING AND CURRENT ROW) AS volr
      FROM y
    ), ev AS (
      SELECT ts_code, time AS t0, rn AS r0, sig,
             (CASE WHEN r1 <= -{d1} THEN 1.5 ELSE 1.0 END * ABS(COALESCE(r3, r1))) AS prio
      FROM x
      WHERE r1 IS NOT NULL AND time >= TIMESTAMP '{start}' AND ((r1 <= -{d1}) {cond3}) AND volr >= {vmin}
        {fcond}
    ), plan0 AS (
      SELECT ts_code, t0, r0, sig, prio,
             row_number() OVER (PARTITION BY ts_code ORDER BY t0) AS k
      FROM ev
    ), plan AS (
      SELECT p.ts_code, p.t0, p.sig, p.prio, p.r0 + {hold} AS r_exit, p.k, x2.time AS t_exit
      FROM plan0 p LEFT JOIN x x2 ON x2.ts_code = p.ts_code AND x2.rn = p.r0 + {hold}
    ), walk AS (
      SELECT ts_code, k, t0, r_exit, t_exit, t_exit AS last_exit, sig, prio, TRUE AS kept
      FROM plan WHERE k = 1
      UNION ALL
      SELECT n.ts_code, n.k, n.t0, n.r_exit, n.t_exit,
             CASE WHEN n.t0 > w.last_exit THEN n.t_exit ELSE w.last_exit END,
             n.sig, n.prio, (n.t0 > w.last_exit)
      FROM walk w JOIN plan n ON n.ts_code = w.ts_code AND n.k = w.k + 1
    ), kept AS (SELECT ts_code, t0, t_exit, sig, prio FROM walk WHERE kept),
    raw AS (
      SELECT ts_code, t0 AS time, 1 AS signal, {w0} * {vs} AS weight, prio, {lev} AS leverage FROM kept
      UNION ALL
      SELECT ts_code, t_exit AS time, 0 AS signal, {w0} * {vs} AS weight, prio, {lev} AS leverage FROM kept
    ), ranked AS (
      SELECT *, row_number() OVER (PARTITION BY time, signal ORDER BY prio DESC, ts_code) AS ord FROM raw
    )
    SELECT ts_code, time, signal, weight, prio, leverage FROM ranked
    WHERE signal = 0 OR ord <= {cap}
    ORDER BY time, ts_code
    """.format(d1=d1, cond3=cond3, hold=hold, cap=cap, w0=w0, lev=lev, vs=vs_expr, start=start,
               vmin=float(p.get("volr_min", 0.0)), fcond=fcond, fsel=fsel)
    return ctx.sql_signal(sql)