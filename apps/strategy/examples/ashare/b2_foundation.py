# -*- coding: utf-8 -*-
r"""基础B2战法 —— 迁移至 A-data 策略层（2026-09-24，方案 v2 架构）

> ## ⚠️ 状态：**历史版本，直连模式下不可直接运行**（2026-10-01 全项目 review 补标）
>
> **现行版 = `b2_lowvol.py`**；本文件与 `b2_managed.py` 都是 2026-09-24 的迁移产物
> （本文件 = v1 骨架，只有入场 + 15 根到期，**无 manage**；b2_managed = 补全状态型口径）。
>
> **为什么跑不动**（同 b2_managed，是 2026-09-28 直连改造的环境变化）：
>   ① CONFIG 缺 `fin_sql` —— `bars="lake"` 要求声明（已参考 b2_managed 的做法：
>      可复用 `b2_managed_ind.sql`，它含本策略 REQUIRES 的全部列）；
>   ② `signals` 的 SQL 是**旧宽表写法**（`FROM bars` 直接取指标列），直连模式下须改
>      `FROM bars b LEFT JOIN ind i ON i.ts_code=b.ts_code AND i.time=b.time`
>      （现行写法见 b2_lowvol.py:135-136）。
>   另：本文件用 `csi800_real`（静态池、成分前视）—— 要真时点结论请用 b2_lowvol.py。
>
> 下文是迁移当时的口径记录，仍有参考价值（尤其与原版 CHESHI 的逐项对账）。

原版：D:\CHESHI\strategies\基础B2战法.py（V9 on_bar 格式，日线，中证800池，2026-06-16）
原版绩效锚点（CHESHI _verify_b2_results.json, jo5/full）：sharpe 1.83、return 121.81%、
  annual 36.71%、drawdown -12.49%、win_rate 61.2%、trades 188、excess +87.19%

== 迁移映射（口径换算，见 工作区/策略层设计_20260923/）==
数据列（宽表快照 b2_wide.parquet，导出时已算好）:
  close/open/high/vol/amount  ← day_adj（后复权；原版前复权 —— 比值类指标等价）
  kdj_j / atr_14              ← ind_day（两边同为 KDJ(9,3,3)+ewm 对齐 pandas，抽样 6/7 天逐值一致；
                                 1 天差 1.34 归因 = 数据源 OHLC 微差：A-data 由 1min 聚合、CHESHI 用 tushare 官方日线）
  ma5/10/20/30, pct_chg       ← 导出时 rolling/lag 算好
单位换算（两处陷阱）:
  amount: A-data 是**元**（原版千元，阈值 5e4=5000万）→ 本策略用 **5e7 元**
  pct_chg: A-data 是**小数**（原版百分数 4.0=4%）→ 本策略用 **0.04**

== 已完整迁移（无状态，可向量化）==
  入场：B1 近10天触发(J最低<5 且 低点日离BBI≤5%) + 当日涨幅≥4%(阳线) +
        上影线/实体≤3% + J<55 + J 自20日低点回升≥5 + 主板 + 成交额过滤
  出场（一期可表达部分）：**15 根到期**（滚动窗口 held 信号，无状态可算）

== 未迁移（架构缺口：依赖持仓/账户状态，需引擎 risk 下沉 —— 下一轮）==
  ✗ 12% 部分止盈（卖半）        ✗ ATR 追踪止损 + 保本抬损 + -5% 硬止损
  ✗ 组合风控（滚动250日DD>15%缩仓 / >25%清仓暂停 / 收窄复产）
  ✗ 组合仓位管理（max_positions=3、每仓 30% 初始资金；现引擎只有 size-fraction 相对现金）
  ⇒ 本轮端到端结果**仅证明链路与信号保真**，绩效不代表原版（无止损/风控必然失真）。
"""

CONFIG = {
    "name": "b2_foundation",
    "freq": "day",
    "universe": ["pool:csi800_real"],   # §5.7 一行真实引用：股票池库（2026-09-29 DuckLake 化 = E:\A-data\ducklake_pools\）解析 800 只（旧注释 586=Excel 剥零 bug，2026-09-24 已修）
    "period": ["20090105", "20260923"],
    "params": {
        # ---- 入场旋钮（原样继承 config，含 2026-08-29/31 寻优结果）----
        "j_oversold": 5,
        "j_overheat": 55,
        "j_rise_min": 5,
        "chg_min": 4.0,            # 原版百分数 → 本策略 /100 使用
        "upper_wick_max": 0.03,
        "bbi_dev_max": 0.05,
        "b1_lookback": 10,         # 近 N 天（窗口行数 = N+1，对齐原版 max(0,t-N) 起点）
        "amount_min": 5.0e7,       # ⚠️ A-data 单位=元（原版 5e4 千元）
        "expire_bars": 15,         # 15 根到期出场（无状态滚动窗）
        # ---- 未迁移（见文件头缺口清单）----
        "max_positions": 3,
        "pct_per_position": 0.30,
        "stop_loss": -0.10,
    },
}

REQUIRES = {
    "fields": ["close", "open", "high", "vol", "amount", "kdj_j", "ma5", "ma10", "ma20", "ma30", "pct_chg"],
    "warmup_bars": 30,
}


def signals(ctx):
    """入场脉冲 → 15 根持有窗口 → 0/1 信号（全部 SQL 向量化，无逐 bar 循环）。"""
    p = CONFIG["params"]
    lb = int(p["b1_lookback"])            #10 → 窗口 11 行（原版 [t-10, t]）
    rise_win = 20                          # 原版 j_hist = [t-20, t] → 窗口 21 行
    exp = int(p["expire_bars"])            #15 → 持有窗 15 行（含入场日）
    chg = p["chg_min"] / 100.0             # 4.0% → 0.04（单位换算）
    chg_min = p["chg_min"]                 # 仅用于 SQL 注释可读
    jo = p["j_oversold"]
    jover = p["j_overheat"]
    jrise = p["j_rise_min"]
    wick = p["upper_wick_max"]
    bdev = p["bbi_dev_max"]
    amt = p["amount_min"]

    q = f"""
    WITH base AS (
      SELECT ts_code, time, open, high, close, amount, kdj_j, pct_chg, ma5, ma10, ma20, ma30,
             min(kdj_j) OVER w1   AS j_min_lb,
             arg_min(time, kdj_j) OVER w1 AS j_low_time,   -- 窗口内 J 最低的日子（tie→最早，对齐 np.argmin）
             count(kdj_j)  OVER w1 AS j_cnt,
             min(kdj_j)    OVER w2 AS j_min20
      FROM bars
      WINDOW w1 AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN {lb} PRECEDING AND CURRENT ROW),
             w2 AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN {rise_win} PRECEDING AND CURRENT ROW)
    ), at_low AS (
      -- B1 低点日的 close 与当时 BBI（5/10/20/30 均值的均值，rolling 含当日 = ma 列在低点日的取值）
      SELECT b.*, l.close AS lo_close, l.ma5 AS lo_ma5, l.ma10 AS lo_ma10,
             l.ma20 AS lo_ma20, l.ma30 AS lo_ma30
      FROM base b
      LEFT JOIN base l ON l.ts_code = b.ts_code AND l.time = b.j_low_time
    ), cond AS (
      SELECT ts_code, time,
        -- C1 B1：近 {lb} 天 J 曾低于超卖线，且低点日收盘离 BBI ≤ 5%
        (j_min_lb IS NOT NULL AND j_min_lb < {jo}
         AND lo_close IS NOT NULL AND lo_ma30 IS NOT NULL AND (lo_ma5+lo_ma10+lo_ma20+lo_ma30) > 0
         AND abs(lo_close / ((lo_ma5+lo_ma10+lo_ma20+lo_ma30)/4.0) - 1.0) <= {bdev}
         AND j_cnt >= 3) AS c_b1,
        -- C2 当日中阳（阳线 + 涨幅 ≥ {chg_min}%；单位换算见文件头）
        (close > open) AS c_yang,
        (pct_chg IS NOT NULL AND pct_chg >= {chg}) AS c_chg,
        -- C3 上影线/实体 ≤ {wick}（yang 保证 body>0；NULL 自动拒）
        ((high - close) / NULLIF(close - open, 0) <= {wick}) AS c_wick,
        -- C4/C5 J 未过热 且 自 20 日低点已回升 ≥ {jrise}
        (kdj_j IS NOT NULL AND kdj_j < {jover}) AS c_j,
        (kdj_j IS NOT NULL AND j_min20 IS NOT NULL AND (kdj_j - j_min20) >= {jrise}) AS c_rise,
        -- 过滤：流动性（元）+ 主板（排除创业板/科创/北交所）
        (amount IS NOT NULL AND amount >= {amt}) AS c_liquid,
        (substr(ts_code, 1, 3) NOT IN ('300', '301', '688')
         AND substr(ts_code, 1, 1) NOT IN ('4', '8')) AS c_board
      FROM at_low
    ), entry AS (
      SELECT ts_code, time,
             (c_b1 AND c_yang AND c_chg AND c_wick AND c_j AND c_rise AND c_liquid AND c_board) AS is_entry
      FROM cond
    ), held AS (
      -- 出场（一期可表达部分）：入场后持有 {exp} 根到期（滚动窗；原版 bars>=15 → next_open 卖）
      SELECT ts_code, time,
             max(is_entry::INT) OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN {exp - 1} PRECEDING AND CURRENT ROW) AS hold
      FROM entry
    )
    SELECT ts_code, time, hold AS signal FROM held ORDER BY ts_code, time
    """
    # 零中转正路：SQL 已输出 ts_code/time/signal 三列且已排序 → 直接声明为全量信号
    #（原 pandas merge 对齐版曾用于 run()，对拍/回测统一改走 run_to_parquet）
    return ctx.sql_signal(q)

    df = ctx.sql(q)
    # 契约：返回值必须与 bars 的**原始行序**逐行对齐（runner 按位置 concat）。
    # 不能 sort —— parquet 导出无全局 ORDER BY，bars 原序 ≠ (code,time) 序；
    # 正确做法：记 bars 原序号 → right merge → 按序号回排。（2026-09-24 对拍抓到此错位）
    kb = ctx.bars()[["ts_code", "time"]].copy()
    kb["_ord"] = range(len(kb))
    # 两侧 time 类型不同（bars=datetime64、SQL 返回 date 对象）→ 统一 YYYY-MM-DD 字符串键
    kb["time"] = kb["time"].astype(str).str[:10]
    df = df.copy()
    df["time"] = df["time"].astype(str).str[:10]
    m = df.merge(kb, on=["ts_code", "time"], how="right")
    m = m.sort_values("_ord", kind="stable").reset_index(drop=True)
    return m["signal"].fillna(0).astype("int64")
