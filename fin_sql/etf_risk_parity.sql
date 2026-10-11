-- 风险平价 + 波动率目标（etf_risk_parity）指标视图 —— 2026-10-11（P2.3）
-- 池 = pool:etf_asset（六类跨资产 ETF，月度重选真时点）；**配置型**消费方：
--   它消费 manage 契约 v5 的目标权重原语（ctx.target_weight），验证"目标仓位"在配置型策略上的价值面
--   （趋势型策略的 A/B 已证伪，见 etf_asset_trend_mw.py）。
-- 口径：价列一律后复权（close = close_adj）；vol=股、amount=元；年化用 244 日。
-- 权重口径：① 只在调仓日（每 reb_days 个交易日）选品；② 趋势闸门 mom120>0（不与因子口径打架）；
--          ③ 取 vol120 最低的 K 只 → **逆波动权重**；④ 组合波动率按 ρ=0.5 简化式缩放（波动率目标）。
CREATE OR REPLACE VIEW ind AS
WITH base AS (
  -- ⚠️ in_universe 必须**逐层显式透传**（本 CTE 用的是列清单而不是 b.*）：
  --    漏了它下游 CTE 就没有该列 ⇒ BinderException（实测踩到）。
  SELECT b.ts_code, b.time, b.close, b.close_raw, b.adj_factor, b.vol, b.amount, b.in_universe,
         b.close / nullif(lag(b.close) OVER wp, 0) - 1.0 AS ret
  FROM bars b
  WINDOW wp AS (PARTITION BY b.ts_code ORDER BY b.time)
),
f1 AS (
  SELECT b.ts_code, b.time, b.close, b.close_raw, b.adj_factor, b.vol, b.amount, b.in_universe, b.ret,
         b.close / nullif(lag(b.close, 120) OVER wp, 0) - 1.0 AS mom120,
         b.close / nullif(lag(b.close, 250) OVER wp, 0) - 1.0 AS mom250,
         avg(b.amount) OVER w60 AS amt60,
         sqrt(greatest(avg(b.ret * b.ret) OVER w120 - avg(b.ret) OVER w120 * avg(b.ret) OVER w120, 0.0))
           * sqrt(244.0) AS vol120
  FROM base b
  WINDOW wp  AS (PARTITION BY b.ts_code ORDER BY b.time),
         w60 AS (PARTITION BY b.ts_code ORDER BY b.time ROWS BETWEEN 59  PRECEDING AND CURRENT ROW),
         w120 AS (PARTITION BY b.ts_code ORDER BY b.time ROWS BETWEEN 119 PRECEDING AND CURRENT ROW)
),
-- 调仓日：按码第 rn 根，rn % 20 = 1（与 etf_asset_trend 同频；K/vol 都是平台）
r AS (
  SELECT f1.*, row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn FROM f1
),
-- 候选：调仓日 + 趋势闸门 + 波动率可得（**成分过滤只作用在候选上**，信号序列不受影响）
cand AS (
  SELECT r.*,
         -- ⚠️ vol120 必须**有下界**：货币/短债 ETF 长期横盘 ⇒ vol120 可为 0，逆波动权重发散
         --    （实测：单只拿到 82.9% 权重、组合退化成单资产）。下界取 2%（年化），低于它的不参选。
         CASE WHEN r.rn % 20 = 1 AND r.mom120 > 0 AND r.vol120 >= 0.02
                   AND coalesce(r.in_universe, TRUE) THEN 1 ELSE 0 END AS is_cand
  FROM r
),
ranked AS (
  SELECT cand.*,
         CASE WHEN is_cand = 1
              THEN row_number() OVER (PARTITION BY time, is_cand ORDER BY vol120 ASC) END AS vol_rank
  FROM cand
),
sel AS (
  SELECT ranked.*, CASE WHEN is_cand = 1 AND vol_rank <= 6 THEN 1.0 / vol120 END AS inv_vol
  FROM ranked
),
norm AS (
  -- 单只上限 25%：K=6 等权时 16.7% < 25% 不受影响；只在退化场景（个别码波动极低）兜底，
  -- 且**不重新归一**（少掉的部分自然留成现金，与波动率目标一致）。
  SELECT sel.*,
         CASE WHEN is_cand = 1
              THEN least(inv_vol / nullif(sum(inv_vol) OVER (PARTITION BY time, is_cand), 0), 0.25) END AS w0
  FROM sel
),
-- 波动率目标：组合 σ ≈ sqrt(ρ·(Σwᵢσᵢ)² + (1−ρ)·Σ(wᵢσᵢ)²)，ρ=0.5；scale = min(1, 目标σ / 组合σ)
scaled AS (
  SELECT norm.*,
         CASE WHEN is_cand = 1 THEN least(1.0, 0.12 / nullif(
              sqrt(0.5 * pow(sum(w0 * vol120) OVER (PARTITION BY time, is_cand), 2)
                   + 0.5 * sum(pow(w0 * vol120, 2)) OVER (PARTITION BY time, is_cand)), 0.0)) END AS vscale
  FROM norm
),
tgt AS (
  -- 🔴 调仓日必须给**每个码**一个值：入选 = 权重、未入选 = **0**（不是 NULL）。
  --    写成"只有入选码有值"会让下面的前向填充把**旧权重一直带下去** ⇒ 掉出目标的码永不卖出
  --    （实测：12 次调仓 0 笔卖出、持仓只增不减）。0 也是"目标"，前向填充会正确传播"退出"。
  SELECT scaled.*,
         CASE WHEN rn % 20 = 1 THEN coalesce(w0 * vscale, 0.0) END AS tw
  FROM scaled
)
SELECT ts_code, time, close, close_raw, adj_factor, vol, amount,
       vol120, mom120, mom250, amt60,
       -- 前向填充：调仓日之间保持当期目标（持仓按此持有到下个调仓日）
       last_value(tw IGNORE NULLS) OVER (PARTITION BY ts_code ORDER BY time) AS tgt_w,
       coalesce(in_universe, TRUE) AS in_universe
FROM tgt
