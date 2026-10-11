-- 跨资产 ETF 趋势轮动（etf_asset_trend）指标视图 —— 2026-10-11
-- 池 = pool:etf_asset（宽基/风格/行业/港股/海外/债券 六类 × 流动性前5，月度重选，真时点）
-- 因子来源 = 因子系统全库筛选（240 条 × 池 etf_asset × 严格门，见 工作区/ETF新策略_20261011/）：
--   长周期动量族（academic_carhart_mom / adata_etf_umd12_1 / adata_etf_mom250）IC 随 horizon 单调升到 h120，
--   是本池唯一成体系的正向信号；组合视角（非重叠）优于池等权。
-- 口径：价列一律后复权（close = close_adj）；vol=股、amount=元。
CREATE OR REPLACE VIEW ind AS
WITH base AS (
  SELECT b.ts_code, b.time, b.close, b.high, b.low, b.close_raw, b.adj_factor, b.vol, b.amount,
         b.close / nullif(lag(b.close) OVER wp, 0) - 1.0 AS ret
  FROM bars b
  WINDOW wp AS (PARTITION BY b.ts_code ORDER BY b.time)
),
cls AS (   -- 资产类别（2026-10-11 风控轮）：板块上限用；名称关键词匹配，优先级取小（与建池同一套元数据）
  -- ⚠️ 必须在**同一条语句**里（fin_sql 只支持单语句：多语句会被消费方包进一个查询 ⇒ ParserException）
  SELECT b.ts_code,
         coalesce(arg_min(k.类别, k.prio),
                  CASE WHEN arg_min(i.行业, i.prio) IS NOT NULL THEN '行业' ELSE '其他' END) AS asset_class
  FROM read_parquet('E:/A-data/parquet_v2/etf/etf_basic.parquet') b
  LEFT JOIN (SELECT 关键词, 类别, CAST(优先级 AS INTEGER) AS prio
             FROM read_csv('E:/A-data/元数据/etf_pools/资产类别关键词.csv', header=true)
             UNION ALL
             SELECT 关键词, 类别, 100 FROM (
               SELECT * FROM read_csv('E:/A-data/元数据/etf_pools/排除关键词.csv', header=true)
             ) WHERE 类别 IN ('海外', '港股', '宽基', '风格')) k
    ON b.name LIKE '%' || k.关键词 || '%'
  LEFT JOIN (SELECT 行业, 关键词, CAST(优先级 AS INTEGER) AS prio
             FROM read_csv('E:/A-data/元数据/etf_pools/行业关键词.csv', header=true)) i
    ON b.name LIKE '%' || i.关键词 || '%'
  GROUP BY 1
),
f1 AS (
  SELECT b.ts_code, b.time, b.close, b.close_raw, b.adj_factor, b.vol, b.amount, b.ret,
         -- 长周期动量（12-1 口径 = 跳过最近 20 日的 250 日动量；筛选族里最强的组合）
         b.close / nullif(lag(b.close, 250) OVER wp, 0) - 1.0            AS mom250,
         b.close / nullif(lag(b.close, 20)  OVER wp, 0) - 1.0            AS mom20,
         b.close / nullif(lag(b.close, 120) OVER wp, 0) - 1.0            AS mom120,
         b.close / nullif(lag(b.close, 60)  OVER wp, 0) - 1.0            AS mom60,
         avg(b.close) OVER w20                                           AS ma20,
         avg(b.close) OVER w60                                           AS ma60,
         avg(b.close) OVER w120                                          AS ma120,
         avg(b.amount) OVER w60                                          AS amt60,
         avg(b.amount) OVER w20                                          AS amt20
  FROM base b
  WINDOW wp  AS (PARTITION BY b.ts_code ORDER BY b.time),
         w20 AS (PARTITION BY b.ts_code ORDER BY b.time ROWS BETWEEN 19  PRECEDING AND CURRENT ROW),
         w60 AS (PARTITION BY b.ts_code ORDER BY b.time ROWS BETWEEN 59  PRECEDING AND CURRENT ROW),
         w120 AS (PARTITION BY b.ts_code ORDER BY b.time ROWS BETWEEN 119 PRECEDING AND CURRENT ROW)
)
SELECT f1.ts_code, f1.time, f1.close, f1.close_raw, f1.adj_factor, f1.vol, f1.amount,
       f1.mom250, f1.mom20, f1.mom120, f1.mom60, f1.ma20, f1.ma60, f1.ma120, f1.amt60, f1.amt20,
       -- 12-1 动量：唯一入选的打分口径（跳过最近 20 日，避开短期反转）
       f1.mom250 - f1.mom20                                            AS mom12_1,
       -- 波动率（60 日已实现，年化）
       sqrt(greatest(avg(f1.ret * f1.ret) OVER w60 - avg(f1.ret) OVER w60 * avg(f1.ret) OVER w60, 0.0))
         * sqrt(244.0)                                                 AS vol60,
       -- 趋势闸门（供可选参数）：收盘 > 120 日均线
       (f1.close > f1.ma120)                                           AS above_ma120,
       (f1.close > f1.ma60)                                            AS above_ma60,
       coalesce(cls.asset_class, '其他')                              AS asset_class
FROM f1
LEFT JOIN cls ON cls.ts_code = f1.ts_code
WINDOW w60 AS (PARTITION BY f1.ts_code ORDER BY f1.time ROWS BETWEEN 59 PRECEDING AND CURRENT ROW)
-- 资产类别（2026-10-11 风控轮新增）：给策略侧做**板块上限**用（回撤归因显示深回撤来自同主题集中暴露：
-- 2026-08 谷底 7 只持仓里 4~5 只是半导体/科技主题 ETF）。
-- 口径：名称关键词匹配，优先级取小（与建池同一套元数据）；宽基/风格/港股/海外 来自 资产类别关键词 + 排除关键词，
--       行业 来自 行业关键词（命中行业关键词即归 行业），都未命中 ⇒ 其他。
-- ⚠️ 只加列、不动既有列与行 ⇒ 既有结果逐位不变（已用 base 跑回归确认）。
