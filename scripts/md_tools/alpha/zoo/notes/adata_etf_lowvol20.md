# adata_etf_lowvol20 —— 因子研究记录

> 本文件由 md_tools alpha note **自动生成**，勿手改（正本 = adata_etf_lowvol20.jsonl，只增不改）。
> 因子定义见 zoo 里的同名 *.jsonl。

## 汇总

- 记录数 **1** ｜ 最新结论 **watch**（20261012T001117617Z）
- 数据范围：csi800_pit 2022-01-04~2026-09-30 daily（universe_mode=daily）

## 逐条

### adata_etf_lowvol20#1　20261012T001117617Z　·　watch

- **数据范围**　csi800_pit 2022-01-04~2026-09-30 daily（universe_mode=daily）
- **测试**　bench + 盈亏比扫描（前 10、持 3 日、无止损）+ 波动率五分组机制验证
- **结论**　IC 全库前列（h1 0.0404 / h3 0.0522，t=7.44）但**前 10 盈亏比 1.095 —— 28 个显著因子里最低** ⇒ 低波动异象 = 小赢小亏，盈亏比天然低；是「盈亏比 ≈ 波动率量级」的直接证据（全池按 20 日波动五分组：V1 1.151 → V5 1.195，而均值 +9.5bp → +0.2bp）
- 指标　ic_h1=0.0404, ic_h3=0.0522, payoff_top10_h3=1.0949, t_h3=7.44, turnover_ann_top=12.03
- 标签　ic-high, payoff-low, lowvol
- 证据　报告/回测/payoff_short_ashare/NOTES.md §四
- 记录人　dsh-agent
