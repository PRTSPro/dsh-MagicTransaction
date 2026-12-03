# crypto_lsr_acd_1h · 运行说明（NOTES）

> 正式注册版（家族 `lsr`），2026-11-28 由老板令固化：把 hyst 主线快照（ACD 信号 + weight 0.10 + leverage 2.0）注册为新策略。
> 声明正本 = 同目录 `crypto_lsr_acd_1h.spec.json`；代码与 `crypto_lsr_hyst_pnl_exit_1h.py` **逐字相同**（只改 CONFIG 的 name/desc 与默认 weight/leverage）。

## 1. 它是什么

- **族**：LSR（Long/Short Ratio，账户数多空比拥挤度）+ 滞回出场。
- **信号**：`lsr_pct` = `count_long_short_ratio` 的 720 根 1h 滚动分位（min_periods=240）。
  - 多头：`lsr_pct < 0.18` 进、`≥ 0.55` 出（几乎长期在场，吃永续正漂移）。
  - 空头：`lsr_pct ≥ 0.80` **且** `oi_pct ≥ 0.90`，再过三道闸；`oi_pct ≤ 0.55` 出（浮盈收紧到 0.30 / 浮亏放宽到 0.65）。
- **ACD 相对父版两处改动**：
  1. **ATR 止损量纲修正**：父版 `a_rel = ATR14(%)/close` 把已归一的 ATR 再除一次价格 ⇒ 阈值 ≈ 5e-5（0.005%），BTC 一根就被止损、低价币永不触发；本版 `a_rel = ATR14/close` ⇒ 2.5×ATR14 ≈ 2.4% 价格。
  2. **空头三道闸**：`ATR14/close ≥ 3%` 不空、`BTC 24h 涨幅 > 5%` 不空、`BTC 相对 720 根均线偏离 > +10%` 不空。
- **硬止损**：2.5 × ATR14 逆向（在信号脚本里实现，引擎侧没有止损列）。

## 2. 复现信号（两步）

```powershell
$PY = "E:\A-data\.venv\Scripts\python.exe"
$W  = "E:\A-data\工作区\LSR_hyst改造_20261128"

# ① ACD 信号表（ATR 修正 + 空头三闸）—— 427,920 行 / 10 币 / 2022-01-01 00:00 ~ 2026-11-18 23:00
& $PY "$W\_生成信号_v2.py" --out "$W\signal_ACD.parquet" `
    --params '{"SHORT_ATR_MAX":0.03,"SHORT_BTC_RET24_MAX":0.05,"SHORT_BTC_MA_MAX":0.10}'

# ② 全池特征表（90 币，胜率研究用；不是策略输入）—— 脚本无参数，直接跑
& $PY "$W\_特征全池_v2.py"
```

信号脚本读 `crypto.kline`(freq=1h) + `crypto.metrics_5m`（按 `date_trunc('hour', ts)` 取桶内最后一笔 ≈ :55），
生成器内部 DEF（改动即换输入，必须重跑回测）：`LONG_ENTER 0.18 / LONG_EXIT 0.55 / SHORT_ENTER_LSR 0.80 /
SHORT_ENTER_OI 0.90 / SHORT_EXIT_OI 0.55 / SHORT_EXIT_LSR_PROFIT 0.30 / SHORT_EXIT_LSR_UNDERWATER 0.65 /
ATR_MULT 2.5 / ATR_SCALE "frac" / SHORT_OI_CHG_MAX 9.9`。

## 3. 复现回测（主线读数）

```powershell
$PY = "E:\A-data\.venv\Scripts\python.exe"
& $PY E:\A-data\scripts\v2\adata.py app strategy backtest `
    --strategy E:\A-data\apps\strategy\examples\crypto\lsr\crypto_lsr_acd_1h.py `
    --start 20220101 --end 20261118 `
    --fill-mode next_open --capital 100000 --converge 4 --exit-fill taker `
    --params '{"weight":0.1,"leverage":2.0,"signal_path":"E:/A-data/工作区/LSR_hyst改造_20261128/signal_ACD.parquet","signal_rows":427920}' `
    --json-out <任务目录>\_envelope.json

cd E:\A-data\apps
& $PY -m strategy verdict --run <上一条 data.artifact_dir> --md <任务目录>\交付读数.md
```

## 4. 读数（2026-11-28 实测，run `报告/回测/crypto_lsr_hyst_pnl_exit_1h/20261128_201541_20220101-20261118_full`）

| 项 | 值 |
|:--|:--|
| 总收益（交付口径） | **+1,020.76%**（+1,020,760 元，本金 10 万） |
| 年化（几何） | +64.05% |
| 夏普 | **1.618** |
| MDD | **−21.72%**（2023-01 起算的回撤区间见 verdict） |
| 成交 / 拒单 | 5,363 / **0**（lev 2.0 把保证金峰值从 109% 压到 ~50%） |
| 胜率 | **32.99%**（2,680 回合；平均赢 +4,438 / 平均亏 −1,534 ⇒ 盈亏比 2.89） |
| alpha 对同池等权 | +47.10%（t=3.87），beta 0.315 |
| alpha 对 BTC | +48.54%（t=3.67），beta 0.352 |
| 三条线 | 夏普 ✓ · MDD ✗（−21.72% vs −20.41%，越线 1.31pp）· alpha ✓✓ ⇒ **不合格** |

**同风险预算版**：`weight=0.082`（配 lev 2.0）⇒ +534.21% / 夏普 1.482 / MDD −19.76% / alpha 同池 +35.32%(t=3.43) ⇒ **三条线全过**。
（该读数来自 hyst 父版 run `20261128_193531`；本版代码相同，--params 换 weight 即可复现。）

## 5. 已知边界（交付必须一并说明）

1. 🔴 **当前不可部署**：信号是外部 parquet，容器部署只传单个 .py。两条路 —— ① 补引擎加密可选列 `lsr_last`/`oi_last`（系统本体，切开发模式）；② 容器侧同步信号表 + 定时重算（运维）。
2. 胜率 ~33%，靠 2.9 倍盈亏比赚钱；右尾极厚（最大单笔 +30.4 万，p50 −390），**胜率单独看没有意义**。
3. 空头腿依赖 OI；OI 断供 ⇒ 静默退化为纯多头，监控要看空头信号行数。
4. 10 币是裸代码清单、pit=false ⇒ **有存活偏差**；单窗口 1783 天、无样本外/滚动验证。
5. 与 `crypto_lsr_hyst_pnl_exit_1h` / `crypto_lsr_step_reversal_1h` 同族同信号，高度相关，不要并行上线。

## 6. 下一步（老板 2026-11-28 指示）

在不损害收益的前提下，过滤「看起来大概率会亏」的入场，提高胜率：
先做入场特征分层诊断（训练 2022-2024 / 测试 2025-2026），候选 = `lsr_pct` 极值、`atr_frac`、`oi_chg24`、
BTC 趋势、资金费、小时/星期、并发仓位数；过滤器落 `versions/` 变体，用全窗回测验证**收益不降**才采纳。
