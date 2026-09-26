-- 连续两期预增池（np_growth2_mainboard）
-- 规则：连续两期单季归母净利润 同比>0 且 环比>0（滚动最新两期），仅主板，公告次日生效
-- 区间源：侧表 np_growth2_intervals（工作区/连续两期预增池_20260926/01 生成全史 CSV → 02 落地，floor=2022-01-01）
-- 新鲜度：财报季更新后重跑 01 → 02 → strategy.exe pool refresh np_growth2_mainboard
-- 早于 2022-01-01 的时点 resolve 返回空（floor 先例同 csi800_mainboard）
SELECT ts_code, valid_from, valid_to
FROM np_growth2_intervals
