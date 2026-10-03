-- A 股跨实现对拍（tests/test_ashare_xcheck.py）用的**最小衍生视图**（2026-10-03 新增）。
--
-- 为什么需要它：`bars="lake"` 要求 CONFIG 声明 fin_sql（sources.py::lake_ind_sql 守门），
-- 而对拍的题目是「撮合引擎 ↔ 收益率路径 oracle」，任何指标列都只是无关变量。
-- 所以这里只把 bars 的价量列直通出来（也顺带证明"最小 fin_sql"是合法形态）。
CREATE OR REPLACE VIEW ind AS
SELECT ts_code, time, open, high, low, close, vol, amount
FROM bars;
