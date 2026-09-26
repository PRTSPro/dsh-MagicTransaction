-- v2 两段式预增池（np_growth2v2_mainboard）
-- 预入池：上一期正式财报双增 + 当季预告增类且下限法推单季环比>0（公告次日生效）
-- 转正：正式财报单季同比>0且环比>0 复核；无预告票回落 v1 时点（v2 = v1 严格超集）
-- 区间源：侧表 np_growth2v2_intervals（工作区/预增池v2两段式_20260926/01 构建、02 十年验证，floor=2022-01-01）
-- 刷新：财报季重跑 01 → 03 → strategy.exe pool refresh np_growth2v2_mainboard
SELECT ts_code, valid_from, valid_to
FROM np_growth2v2_intervals
