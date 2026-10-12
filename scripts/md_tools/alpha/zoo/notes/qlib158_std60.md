# qlib158_std60 —— 因子研究记录

> 本文件由 md_tools alpha note **自动生成**，勿手改（正本 = qlib158_std60.jsonl，只增不改）。
> 因子定义见 zoo 里的同名 *.jsonl。

## 汇总

- 记录数 **4** ｜ 最新结论 **watch**（2026-10-12 00:11Z）
- 数据范围：csi800_pit 2022-01-04~2026-09-30 daily (universe_mode=daily) ／ csi800_pit 2022-01-04~2026-09-30 daily（universe_mode=daily）；真引擎 capital=1e6，五件套 next_open/close/defer3 ／ csi800_pit 2022-01-04~2026-09-30 daily（alpha bench 面板 1139 只 × 1150 日） ／ csi800_pit 2022-01-04~2026-09-30 daily（universe_mode=daily）

## 逐条

### qlib158_std60#1　2026-10-12 00:10Z　·　usable

- **数据范围**　csi800_pit 2022-01-04~2026-09-30 daily (universe_mode=daily)
- **测试**　全库 240 因子逐个算固定持有期盈亏比：池内前 5/前 10，T+1 开盘买、持 1/3/5/10/20/60 日收盘卖，无止损无止盈；同时算日聚类 t 与胜率
- **结论**　h5 前 10 盈亏比 1.374（240 因子里最高）；h5 前 10 均值 +67.3bp、t_day=3.39；240 因子盈亏比中位数≈全池基线（h5 1.173 vs 1.161）⇒ 因子选择对盈亏比无系统性影响，本因子是极少数例外
- 指标　h5_k10_avg_loss=-6.048, h5_k10_avg_win=8.312, h5_k10_mean_bp=67.3, h5_k10_payoff=1.374, h5_k10_t_day=3.39
- 标签　payoff, volatility
- 证据　工作区/因子策略_20261011/_63_all240.py ／ 工作区/因子策略_20261011/all240_payoff.csv
- 记录人　dsh-agent

### qlib158_std60#2　2026-10-12 00:10Z　·　usable

- **数据范围**　csi800_pit 2022-01-04~2026-09-30 daily（universe_mode=daily）；真引擎 capital=1e6，五件套 next_open/close/defer3
- **测试**　池内 z(std60) 取前 5 + 择时闸门（池成分等权指数 > MA20 且 > MA60）+ 持有 5 交易日、零止损零止盈；真引擎回测 + 两段子窗 + 重放对拍 + 去闸门消融
- **结论**　盈亏比 1.682（净 1.649）/ 子窗 1.719 · 1.627 / 逐笔毛期望 +149.8bp（t=2.23）/ 全期 +32.41% vs 同池等权 +30.04% / n=281 笔。**去掉闸门与一切出场规则后因子本身仍有 1.626** ⇒ 盈亏比来自选股口径，不是出场制造的
- 指标　exp_gross_bp=149.8, exp_net_bp=137.8, mdd=0.1159, n=281, nogate_payoff=1.6263, payoff=1.682, payoff_net=1.649, sharpe=0.676, subA_payoff=1.7185, subB_payoff=1.6269, total_return=0.3241
- 标签　payoff, strategy
- 证据　报告/回测/payoff_short_ashare/NOTES.md ／ apps/strategy/examples/ashare/payoff_short_ashare.py
- run　20261011_232234_20220104-20260930_full
- 记录人　dsh-agent

### qlib158_std60#4　2026-10-12 00:11Z　·　usable

- **数据范围**　csi800_pit 2022-01-04~2026-09-30 daily（alpha bench 面板 1139 只 × 1150 日）
- **测试**　md_tools alpha bench --alphas qlib158_std60 --pool csi800_pit --horizons 1,3,5 --horizon 5 --strict --oos-folds 4（BH-FDR + 分层组合 + 随机对照 + 4 折 OOS）
- **结论**　IC h5 -0.0293（t=-4.15，BH-FDR 显著 q=0.000）；4 折 IC t = -5.04 / -2.05 / +0.16 方向一致（分类 reversed_strict）；分层组合净年化 11.01%（全库 240 因子最高）；容量 5.15 亿（最高）、换手 6.56x/年（低）、收益集中度 2.49（低）
- 指标　cap_adv_median=514879606.34, fold_t_max=0.1609, fold_t_median=-2.0467, fold_t_min=-5.0362, ic_h5=-0.0293, perf_ann_net_top=0.1101, t_h5=-4.15, turnover_ann_top=6.5631
- 标签　bench, oos
- 证据　报告/因子/alpha_bench_sel_2022-01-04_2026-09-30_20261011T151939588Z
- 记录人　dsh-agent

### qlib158_std60#5　2026-10-12 00:11Z　·　watch

- **数据范围**　csi800_pit 2022-01-04~2026-09-30 daily（universe_mode=daily）
- **测试**　风险消融：① 去闸门 ② 加 vol_max=2% 波动过滤 ③ 显著性口径对照（逐笔 t vs 按入场日聚类 t）④ 全库 h1 持有期约束检查
- **结论**　⚠️ 选择偏差：同一样本内从 240 因子里挑出（真样本外切分未做，缓解 = BH-FDR + 4 折方向一致 + 双窗一致）；⚠️ 高波动篮子单笔风险大（avg_win 9.35% / avg_loss -5.56%，回撤 11.6%）；⚠️ n=281，逐笔 t=2.23 但**按入场日聚类 t=1.49**；⚠️ 加 vol_max=2% 会把盈亏比打到 1.124 且期望 -48.9bp（与因子自相矛盾）；⚠️ h1 持有期全库 0/240 因子达标 ⇒ 不能更短
- 指标　t_day_cluster=1.49, t_trade=2.23, volfilt_exp_bp=-48.9, volfilt_payoff=1.1244
- 标签　risk, caveat
- 证据　报告/回测/payoff_short_ashare/NOTES.md §七
- 记录人　dsh-agent
