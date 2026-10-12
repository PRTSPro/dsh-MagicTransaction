# academic_rmw —— 因子研究记录

> 本文件由 md_tools alpha note **自动生成**，勿手改（正本 = academic_rmw.jsonl，只增不改）。
> 因子定义见 zoo 里的同名 *.jsonl。

## 汇总

- 记录数 **1** ｜ 最新结论 **usable**（20261012T001117643Z）
- 数据范围：csi800_pit 2022-01-04~2026-09-30 daily（universe_mode=daily）

## 逐条

### academic_rmw#1　20261012T001117643Z　·　usable

- **数据范围**　csi800_pit 2022-01-04~2026-09-30 daily（universe_mode=daily）
- **测试**　bench + 盈亏比扫描（前 10、持 3 日、无止损）
- **结论**　IC h1 0.0424 / h3 0.0567（t=7.12，全库最高之一）；**换手 4.53x/年（全库最低）**、收益集中度 1.83（最低，最不依赖少数几只）；前 10 盈亏比 1.162（偏低 —— 质量/低波动类的通病）
- 指标　ic_h1=0.0424, ic_h3=0.0567, payoff_top10_h3=1.1623, ret_top5pct_share=1.8338, t_h3=7.12, turnover_ann_top=4.5323
- 标签　ic-high, turnover-low, payoff-low
- 证据　报告/回测/payoff_short_ashare/NOTES.md §2.2
- 记录人　dsh-agent
