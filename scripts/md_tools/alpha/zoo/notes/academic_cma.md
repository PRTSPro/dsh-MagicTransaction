# academic_cma —— 因子研究记录

> 本文件由 md_tools alpha note **自动生成**，勿手改（正本 = academic_cma.jsonl，只增不改）。
> 因子定义见 zoo 里的同名 *.jsonl。

## 汇总

- 记录数 **1** ｜ 最新结论 **usable**（20261012T001117669Z）
- 数据范围：csi800_pit 2022-01-04~2026-09-30 daily（universe_mode=daily）

## 逐条

### academic_cma#1　20261012T001117669Z　·　usable

- **数据范围**　csi800_pit 2022-01-04~2026-09-30 daily（universe_mode=daily）
- **测试**　bench + 盈亏比扫描（前 10、持 3 日、无止损）
- **结论**　**28 个 BH 显著因子里前 10 盈亏比最高（1.218，h3）**；IC h3 0.0217（t=5.06）、h5 0.0244；换手 6.89x/年、容量 2.38 亿；⇒ 「盈亏比优先」档的候选（但均值 t 仅 1.2 左右，不如 std60）
- 指标　ic_h3=0.0217, payoff_top10_h3=1.2176, t_h3=5.06, turnover_ann_top=6.8852
- 标签　payoff, value
- 证据　报告/回测/payoff_short_ashare/NOTES.md §2.2
- 记录人　dsh-agent
