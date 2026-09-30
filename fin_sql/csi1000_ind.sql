-- 中证1000 策略衍生视图（bars="lake" 直连模式；ctx 建 ind 视图，策略 SQL JOIN bars）
-- 单一职责：MACD(12,26,9) 指标列 —— 直接取指标库 ind_day 的 macd_dif/macd_dea/macd_hist
--   （Rust build-ind 口径：day_adj 后复权收盘上的 EMA12/EMA26/DEA9，见 scripts/md_tools/src/ind.rs；
--    打样对拍与 pandas ewm(adjust=False) 逐位零差，见 工作区/MACD中证1000回测_20260930/_10_口径打样.py）。
-- ⚠️ 成分过滤**不在这里做**（2026-09-30 池资产化）：由框架物化的 bars.in_universe 列承担 ——
--    策略 CONFIG 声明 universe=["pool:csi1000_pit"] + universe_mode="daily" 即可，
--    数据源期（apps/strategy/sources.py）按池区间展开出"当日是否在池"。
--    旧版本文件曾在此自行 LOAD/ATTACH ducklake_pools 并 JOIN index_cons_history 造 in_csi1000
--    —— 那是硬编码绝对路径的第三份路径源（另两份：universe.py / lakedb.py），已移除。
-- 指标库连接由 ctx 提供（别名 indlake，见 apps/strategy/ctx.py::_open_con）。
CREATE OR REPLACE VIEW ind AS
SELECT b.ts_code, b.time,
       d.macd_dif, d.macd_dea, d.macd_hist
FROM bars b
LEFT JOIN indlake.ind_day d
       ON d.ts_code = b.ts_code AND d.trade_date = b.time;
