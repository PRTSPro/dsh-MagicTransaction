# qlib158_min60 —— 因子研究记录

> 本文件由 md_tools alpha note **自动生成**，勿手改（正本 = qlib158_min60.jsonl，只增不改）。
> 因子定义见 zoo 里的同名 *.jsonl。

## 汇总

- 记录数 **2** ｜ 最新结论 **usable**（2026-10-14 08:45Z）
- 数据范围：2016-01-04~2026-10-12 · 29 只主力连续码（fut 日线面板 2613 日 / in_universe 85.8%） ／ 期货日线 2015-01-05~2026-10-13（2858 交易日）；池A=8 品种主力连续码(C/FG/RM/SA/CS/M/MA/RB)，池B=1万元档 4 品种(C/FG/RM/SA)

## 逐条

### qlib158_min60#1　2026-10-13 12:56Z　·　usable

- **数据范围**　2016-01-04~2026-10-12 · 29 只主力连续码（fut 日线面板 2613 日 / in_universe 85.8%）
- **测试**　全库 209 条扫描（排除 amount/vwap 族 31 条）→ 严格门（BH-FDR α=0.05 + 配对 t vs 随机对照 5 seeds + OOS 70/30）→ 两子窗（2016-2021 / 2022-2026）→ 成本敏感性 0/2/5bp
- **结论**　同族（`ts_min(low,60)/close`，数值高 = 价贴近 60 日低点）：H=20 IC +0.0855（t=+13.96）、两子窗同号（+0.0998/+0.0744）、净年化 +13.1% / 夏普 0.84 / MDD 22.3% / 年换手 7.7x。与 ma 族同源（都是「离均线/极值的距离」）。
- 指标　ann_net_top=0.1309, ic_h20=0.0855, sharpe=0.84, t_h20=13.96
- 标签　fut, reversal, 全库扫描
- 证据　报告\因子\alpha_bench_sel_auto_auto_20261013T125315349Z\rows.csv
- run　alpha_bench_sel_auto_auto_20261013T124927823Z
- 记录人　agent

### qlib158_min60#2　2026-10-14 08:45Z　·　usable

- **数据范围**　期货日线 2015-01-05~2026-10-13（2858 交易日）；池A=8 品种主力连续码(C/FG/RM/SA/CS/M/MA/RB)，池B=1万元档 4 品种(C/FG/RM/SA)
- **测试**　alpha bench --source fut H=20 + 严格门(BH-FDR α=0.05 + 随机对照 5 seeds + OOS 70/30)，两池各跑一遍
- **结论**　两池唯一同时 confirmed_alive 的因子。池A IC_h20=+0.0492 t=+5.43 q=1.79e-06；池B IC_h20=+0.0889 t=+5.96 q=1.91e-07（小池更强）。IC 随 horizon 单调升(1→5→20)，属反转族(ts_min(low,60)/close)。⚠️ 组合视角 ordTop 池A +9.5%/池B −2.1%，因 hold_n_top≈1（top 组只持 1 个合约）⇒ 单票特质风险主导，IC 显著但组合层不可直接兑现。年换手 6.9~7.9x。
- 指标　hold_n_top=1.0, ic_h20_a=0.0492, ic_h20_b=0.0889, q_bh_a=1.79e-6, q_bh_b=1.91e-7, t_h20_a=5.43, t_h20_b=5.96, turnover_ann=6.9
- 标签　fut,reversal,liquidity
- run　alpha_bench_sel_2015-01-01_2026-10-13_20261014T084412857Z
- 记录人　prod-mode
