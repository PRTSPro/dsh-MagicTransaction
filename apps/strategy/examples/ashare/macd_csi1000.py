# -*- coding: utf-8 -*-
r"""中证1000 · MACD 日频趋势策略（macd_csi1000）

定位：经典日线 MACD(12,26,9) **金叉进场 / 死叉离场**，标的限**中证1000 当日成分股**。

数据源与口径（2026-09-29/30 在役口径）：
- bars="lake" **双视图**：open/high/low/close = 后复权（信号）、raw_* = 原始价（撮合/涨跌停/
  手数/资金），除权除息会计层默认开启（消费 parquet_v2\xdxr\）；
- 指标：macd_dif/macd_dea/macd_hist **直接取 ducklake_ind**（Rust build-ind 口径：
  day_adj 后复权收盘上的 EMA12/EMA26/DEA9，见 scripts/md_tools/src/ind.rs），
  策略侧不自算 EMA —— 口径统一、可复现；打样对拍见
  工作区\MACD中证1000回测_20260930\_10_口径打样.py；
- 成分：CONFIG.universe = pool:csi1000_pit（**真时点区间**，csindex 调样公告链重建，
  锚点官方 cons.xls 2026-09-29，floor 2022-06-11）。universe 解析 = 区间重叠**并集**
  （pool-cli 技能 §6：池区间不下推引擎）→ **逐日成分由框架物化的 `bars.in_universe` 列承担**
  （CONFIG.universe_mode="daily"，2026-09-30 池资产化；旧版靠 fin_sql 自造 in_csi1000，已退役）。

信号（滞回状态机：0→1 金叉买入、1→0 死叉卖出）：
  买入：DIF 上穿 DEA（dif>dea 且 前一根 dif<=dea）且当日为成分 且 成交额 ≥ min_amount
        （可选 require_dif_positive：只做零轴上方金叉）
  卖出：DIF 下穿 DEA（dif<dea 且 前一根 dif>=dea）——**与成分状态无关**
        （调出指数不强平：出场只认死叉；与 universe=并集的既有语义一致）
  同日多候选：prio_mode = "amount"（成交额大者优先）/ "none"（代码序）

仓位（pipeline 读 params → 引擎机制）：max_positions / pct_per_position，
引擎口径 = 每次买入 cash × pct_per_position × 0.95，lot=100。

已知取舍（如实声明）：
- 无 manage：不做止损、不加仓、不按持有期到期——出场只有死叉一条路；
- 冷启动：窗口首日无持仓（窗外金叉不进仓，其后的死叉卖出决策因无仓被引擎忽略）；
- 资金 1e5 时单手粒度粗（部分中价股只能买 1~3 手），绩效对 lot 取整敏感属预期。
"""

CONFIG = {
    "name": "macd_csi1000",
    "freq": "day",
    "universe": ["pool:csi1000_pit"],      # 真时点中证1000 成分
    "universe_mode": "daily",              # 逐日成分：数据源期物化 bars.in_universe（2026-09-30 池资产化）
    "period": ["20240101", "20260928"],    # 下单窗口 = 用户要求区间（数据到 2026-09-28）
    "bars_start": "20230101",              # 装配起点：多备一年，供窗外状态演化
    "fin_sql": "csi1000_ind.sql",          # 只给 MACD 指标列（成分过滤已上提为框架列）
    "params": {
        # ---- 入场旋钮 ----
        "require_dif_positive": False,     # True = 只在 DIF>0（零轴上方）接金叉
        "require_member": True,            # True = 只买当日成分（PIT）；False = 只按并集（对照用）
        "exit_mode": "dea_cross",          # dea_cross = 死叉离场（经典）；dif_zero = DIF 下穿零轴离场（慢出场，抗来回打脸）
        "min_amount": 2.0e7,               # 成交额下限（元/日）；中证1000 小盘流动性筛
        # ---- 仓位（引擎机制，pipeline 自动读）----
        "max_positions": 10,
        "pct_per_position": 0.10,          # frac 模式：每次买入 = 可用现金 × 0.10
        # 下单口径（2026-09-30 实测修正）：
        #   "frac"     = 引擎旧语义（现金比例）——**满仓后新单极小**：现金被占用后
        #                0.10×剩余现金常不足一手 → 大量"资金不足"拒单，平均每笔仅
        #                ~3.6k（初始资金 1e5），固定 5 元最低佣金被放大（实测 7.4% 拖累）；
        #   "notional" = 策略输出 qty（等名义仓位 = notional_per_position 元），
        #                仓位粒度稳定、费用占比可比 —— 高换手策略的正路。
        "sizing_mode": "notional",
        "notional_per_position": 9500.0,   # 须与 pl capital 配套：capital/max_positions×0.95
        # ---- 同日多候选排序（契约 v3 prio；升序=优先）----
        "prio_mode": "amount",             # amount = -成交额（大者先） / none = 代码序
    },
}

REQUIRES = {
    # 直连模式下 REQUIRES.fields 校的是 **ind 视图列**（ctx._open_con）
    "fields": ["macd_dif", "macd_dea"],
    "warmup_bars": 0,     # 指标在 ducklake_ind 内已按全历史收敛，无需策略侧预热
}


def signals(ctx):
    """MACD 金叉/死叉滞回状态机（全量化 SQL，零 pandas 中转）。

    防前视：只有 lag()（向后看）；金叉/死叉都用"前一根 vs 当前"的交叉判定，
    成交错位由引擎 T+1 开盘（fill_mode=next_open）承担。
    """
    p = CONFIG["params"]
    t_start = str(CONFIG["period"][0])
    zero_filter = "dif > 0" if p.get("require_dif_positive") else "TRUE"
    # 成分过滤走框架列 in_universe（bars 自带；不再需要策略 join 池区间表）
    member_filter = "in_universe" if p.get("require_member", True) else "TRUE"
    exit_mode = str(p.get("exit_mode", "dea_cross"))
    # 出场条件（两种口径）：死叉 = DEA 下穿；慢出场 = DIF 跌破零轴
    exit_cond = ("dif < dea AND dif1 >= dea1" if exit_mode == "dea_cross"
                 else "dif < 0 AND dif1 >= 0")
    amt = float(p["min_amount"])
    prio_expr = {
        "none": "NULL::DOUBLE",
        "amount": "-amount",
    }[str(p.get("prio_mode", "amount"))]
    mode = str(p.get("sizing_mode", "notional"))
    if mode == "notional":
        notional = float(p["notional_per_position"])
        # 用决策日**原始价收盘**估次日开盘可买股数（撮合在原始价上、lot=100）；
        # 次日跳空高开导致资金不足时由引擎自然拒单（真实约束，不额外放宽）。
        qty_expr = (f"CASE WHEN e = 1 THEN "
                    f"CAST(floor({notional} / NULLIF(close_raw, 0) / 100.0) AS BIGINT) * 100 "
                    f"END")
    else:
        qty_expr = "NULL::BIGINT"

    q = f"""
    WITH j AS (
      SELECT b.ts_code, b.time, b.amount, b.close_raw, b.in_universe,
             i.macd_dif AS dif, i.macd_dea AS dea,
             lag(i.macd_dif) OVER w AS dif1,
             lag(i.macd_dea) OVER w AS dea1
      FROM bars b
      LEFT JOIN ind i ON i.ts_code = b.ts_code AND i.time = b.time
      WINDOW w AS (PARTITION BY b.ts_code ORDER BY b.time)
    ), ev AS (
      SELECT ts_code, time, amount, close_raw, in_universe, dif, dea, dif1, dea1,
        CASE
          -- 买入：金叉 + 当日成分 + 流动性 +（可选）零轴上方
          WHEN strftime(time, '%Y%m%d') >= '{t_start}'
           AND ({member_filter}) AND amount IS NOT NULL AND amount >= {amt}
           AND dif IS NOT NULL AND dea IS NOT NULL
           AND dif1 IS NOT NULL AND dea1 IS NOT NULL
           AND dif > dea AND dif1 <= dea1
           AND ({zero_filter}) THEN 1
          -- 卖出：{exit_mode}（不看成分）
          WHEN strftime(time, '%Y%m%d') >= '{t_start}'
           AND dif IS NOT NULL AND dea IS NOT NULL
           AND dif1 IS NOT NULL AND dea1 IS NOT NULL
           AND ({exit_cond}) THEN 0
          ELSE NULL
        END AS e
      FROM j
    )
    SELECT ts_code, time,
           coalesce(last_value(e IGNORE NULLS) OVER (PARTITION BY ts_code ORDER BY time
                    ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW), 0)::INT AS signal,
           {qty_expr} AS qty,
           {prio_expr} AS prio
    FROM ev ORDER BY ts_code, time
    """
    return ctx.sql_signal(q)
