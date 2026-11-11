-- weight 协议样例（t_weight_demo）的最小衍生视图
-- 目的：`bars="lake"` 直连模式要求 CONFIG 声明 fin_sql；本策略只用 bars 的价量列，
-- 不需要任何因子列 ⇒ 这里只投影一个**零计算**的 ind 视图（保留 ts_code/time 供 JOIN）。
--
-- ⚠️ 不是"跳过 ind"：直连模式下 pipeline 会 `CREATE OR REPLACE VIEW ind AS …`，
--    缺这个文件会直接 `bad_args`（`bars="lake" 要求 CONFIG 声明 fin_sql`）。
CREATE OR REPLACE VIEW ind AS
SELECT ts_code, time, close, amount
FROM bars;
