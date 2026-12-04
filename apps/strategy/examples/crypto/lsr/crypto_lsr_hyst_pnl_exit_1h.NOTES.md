# crypto_lsr_hyst_pnl_exit_1h · NOTES

> 状态：**registered**（2026-11-20 注册 / 2026-11-28 改造并重签）
> 家族：加密 · LSR（Long/Short Ratio，账户数多空比）族 · 多空非对称变体
> 代码指纹：`72bd796be8f9ccb1c8bfd80752cba4bb0d62ed8de0313eaf56cfeb77aabfb859`
> 同族：`crypto_lsr_step_reversal_1h` / `crypto_lsr_step_wide_stop_1h`（1h）、`top_lsr/crypto_funding_toplsr_4h`（4h）
> 🔴 与主推版 `crypto_lsr_step_reversal_1h` 同一 lsr_pct 家族、高度相关 —— **不要两条一起上**。

## 1. 一句话

散户账户数多空比到极端时反向做，但把仓位拆成不对称两腿：**多头几乎长期在场**（吃永续正漂移），
**空头只在「极度看多 + 杠杆真堆上去」双条件同时成立时才开**（危机对冲腿），出场按浮盈亏切换阈值。

## 2. 机制（研究常量全在信号生成脚本里，策略文件只消费成品信号）

| 动作 | 条件 | 常量 |
|:--|:--|:--|
| 多开 | lsr_pct < 0.18 | `LONG_ENTER` |
| 多平 | lsr_pct ≥ 0.55 | `LONG_EXIT` |
| 空开 | lsr_pct ≥ 0.80 **且** oi_pct ≥ 0.90 | `SHORT_ENTER_LSR` / `SHORT_ENTER_OI` |
| 空平 | oi_pct ≤ 0.55（浮盈收紧 0.30 / 浮亏放宽 0.65） | `SHORT_EXIT_OI` / `..._PROFIT` / `..._UNDERWATER` |
| 硬止损 | 2.5 × ATR14 逆向 | `ATR_MULT` |

- 分位口径：`rolling(720, min_periods=240)` 的 1h 滚动分位（720 根 = 30 天）。
- 1h bar = 桶起点；LSR/OI 取桶内**最后一笔 5m 观测**（≈ :55，无未来函数）；ATR14 用 1h TR。
- 引擎只认边沿（`lag` + 符号翻转），策略 `signals()` 负责把目标敞口序列压成边沿，`manage()` 不参与出场。

## 3. 数据依赖（2026-11-28 实测）

- 信号：外部 parquet（`ts_code/time/signal` ∈ {−1,0,+1}），由 `工作区/LSR_hyst改造_20261128/_生成信号.py` 从 lake 一键复现。
- 因子源：`ducklake_crypto_v2` 的 `metrics_5m`（`count_long_short_ratio` + `sum_open_interest`）+ `kline`(1h)。
- 10 币口径覆盖：`metrics_5m` 2020-09-01 → 2026-11-26 共 5,376,200 行，`sum_open_interest` 非 NULL **100%**、`count_long_short_ratio` 非 NULL **98.9%**。
- 🟢 **更正**：旧文档「库内 OI 只有 75 天」指的是 `crypto.open_interest` 表，对 `metrics_5m` 不成立。

## 4. 🔴 已修复缺陷：ATR 硬止损量纲错（本族最贵的单点 bug）

- v6 因子写 `a_rel = ATR14(%) / close` —— ATR 已按价格归一，再除一次价格 ⇒ 阈值 ≈ 2.5×(0.94/40000) ≈ **5e-5（0.005%）**。
- 后果：BTC 多头**中位持仓 2 根**（任何逆向跳动即止损），且**币价依赖** —— BTC/ETH/BNB/SOL/ZEC 触发（500/480/321/72/89 次），DOGE/ADA/XRP/NEAR/LINK **一次都不触发**（低价币上等于没有止损）。
- 修正：`a_rel = ATR14 / close` ⇒ 阈值 ≈ 2.4% 价格；多头止损 1463→837、空头 624→247，BTC 多头中位持仓 2→46 根。
- 同窗口对拍：修正 vs 复刻 = 收益 +573.47% → **+805.98%**、夏普 1.345 → **1.501**、MDD −28.09% → **−22.67%**。

## 5. 全周期读数（20220101~20261118，1783 天；`--fill-mode next_open --capital 100000 --converge 4 --exit-fill taker`，1x 敞口）

| 版本 | 信号 | weight | 总收益 | 年化(几何) | 夏普 | MDD | 成交/拒单 | 三线 |
|:--|:--|--:|--:|--:|--:|--:|:--|:--|
| A 复刻线上版 | asis | 0.10 | +573.47% | +47.80% | 1.345 | −28.09% | 7684/54 | ✗ MDD |
| B ATR 修正 | atrfix | 0.10 | +805.98% | +57.05% | 1.501 | −22.67% | 5561/48 | ✗ MDD |
| C 风险预算 | atrfix | 0.088 | +612.95% | +49.53% | 1.484 | −20.97% | 5609/0 | ✗ MDD |
| **E 主推 风险预算** | atrfix | **0.082** | **+534.21%** | **+45.99%** | **1.482** | **−19.76%** | 5609/0 | **✓ 全过** |

E 版三条线：夏普 1.482 ≥ 1.00 ✓ / MDD 19.76% ≤ 20.41% ✓ / alpha 对 pool_equal_weight **+35.32%(t=3.43)** ✓、对 btc **+36.42%(t=3.30)** ✓（β 中性，1x）。
beta 0.248/0.280，超额同基期 +518.64pp / +502.07pp，胜率 32.5%，手续费 80,694、资金费净支出 4,009，回撤 2025-10-11→2026-04-29 未修复。

**回测复现命令**（在 `E:/A-data/apps` 下）：

```
E:/A-data/.venv/Scripts/python.exe -m strategy backtest `
  --strategy examples/crypto/lsr/crypto_lsr_hyst_pnl_exit_1h.py `
  --start 20220101 --end 20261118 --fill-mode next_open --capital 100000 --converge 4 --exit-fill taker `
  --params "{\"signal_path\":\"E:/A-data/工作区/LSR_hyst改造_20261128/signal_atrfix.parquet\",\"signal_rows\":427920,\"weight\":0.082}"
```

信号重建：`python 工作区/LSR_hyst改造_20261128/_生成信号.py --out <parquet>`（默认 frac 口径 = 修正版；`--params {}` 里 ATR_SCALE=pct 可复刻 v6）。

## 6. 已知边界 / 未验证项（交付时一并交代，别当已验证）

1. **单窗口** 1783 天，无 sweep / 滚动 / 样本外证据；年化是外推值。
2. **成本敏感性未测** —— 加密域不能用 `strategy stress`（只支持 day 频），要测需同策略重跑带 `--taker-rate/--maker-rate/--slippage` 对比。
3. **存活偏差**：宇宙是裸代码清单 10 只（`pit=false`），取自当前在架标的，不含已下架；`daily_universe` 时点池未接入回测。
4. **基准不可互换**：`pool_equal_weight`（+18.24%）/ `_daily`（+16.96%）/ `_daily_true`（+13.57%）三者不同源，alpha 读数须注明基准。
5. **风险预算参数是单窗口最优附近取整**（0.082）—— 上线前应按滚动多窗口最差 MDD 复核，不能拿单窗口最优点当上线依据。
6. 胜率 32.5% 是设计形态（靠盈亏比赚钱），持仓体验差、执行易中途放弃。

## 7. 运行期守卫（2026-11-28 新增，fail-closed）

- `weight ∈ (0,1]`、`leverage > 0`，违者 `bad_args`；
- `signal_path` 必填（空 ⇒ `bad_args`）；
- **覆盖校验** `strict_coverage`（默认开）：币数 == CONFIG.universe、`min(time) <= period[0]`、`max(time) >= period[1]`、`signal_rows`（>0 时）核对行数、`|distinct signal| <= 3`；不符立刻拒跑，而不是静默 0 成交出假读数。

## 8. 相关落点

- 策略：`apps/strategy/examples/crypto/lsr/crypto_lsr_hyst_pnl_exit_1h.py`
- 声明：`crypto_lsr_hyst_pnl_exit_1h.spec.json`（同目录）
- 审计：`crypto_lsr_hyst_pnl_exit_1h.REVIEW.md`（同目录，2026-11-22 首轮 review）
- 信号生成 / 对拍 / 交付读数 / 热力图：`工作区/LSR_hyst改造_20261128/`
- 回测产物：`报告/回测/crypto_lsr_hyst_pnl_exit_1h/20261128_1934*` 与 `20261128_1935*`
