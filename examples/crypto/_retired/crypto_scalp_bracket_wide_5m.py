# -*- coding: utf-8 -*-
r"""加密 5m **括号剥头皮 · 宽标的变体**（73 只）

> 由 `_gen_wide.py` 从 `crypto_scalp_bracket_5m.py` 生成（逻辑逐字一致，只换 universe）。
> 目的：把频次从 13 只的 0.16 笔/天提上去（用户目标：日化 1%）。

原始：加密 5m **括号剥头皮**（crypto_scalp_bracket_5m，2026-10-07）—— 为 10x 设计的形状。

> 🟢 **定稿（2026-10-07 冻结）**：参数 = 单根跌≥2% + 布林(120,2) 过滤 + 触发根振幅≤3% + **无止盈** +
> 3% 灾备止损 + 最长持 40 根 + 10x + 顺序打包（gap=0）。实测 **+19.50% / 年化 +6.57% / 夏普 1.36 /
> 回撤 3.52%**，样本外 1 年 **+13.76% / 夏普 2.67**。**改动任何参数前先读 `报告\回测\crypto_scalp_bracket_5m\NOTES.md`
> 的判据与未决项**（尤其：频次仅 4 笔/月，单月样本不足以判断参数优劣）。

## 为什么换形状（前三轮失败的机理）
| 起点 | 结果 | 死因 |
|:--|:--|:--|
| 方向性 + 固定持有 1 小时 + 10x | −34% | 持有期长 ⇒ **单根 bar 跨越 9.6% 强平线**（实测 1.9% 的交易强平，吃掉 ~50% 权益） |
| 市场中性配对价差（S/BTC z 回复） | 毛 +1.1bp | 1m/5m 上价差振幅（几 bp）**比两腿成本 24bp 小一个量级** |
| 紧括号（本文件） | **+23.9bp/笔** | 无 —— 这是唯一跨两段、跨标的、显著的结构 |

## 结构
- **触发**：单根 5m 跌 ≥2%（流动性冲击 / 强平瀑布）→ 次根开盘**做多**（双向开关见 `enable_short`）
- **出场（括号）**：持有窗内**首次**触
  `high ≥ 入场×(1+tp)`（止盈，默认 +100bp）或 `low ≤ 入场×(1−sl)`（止损，默认 −50bp）
  ⇒ 出场决策落在**击穿那根**，成交取其**次根开盘**（跳空会滑出去，不假设能在 TP/SL 价成交；
  同一根同时触及 ⇒ **按止损先成交**，保守）
- **未触任何一边**：`hold_bars`（默认 10 根 = 50 分钟）后开盘平掉
- **持仓打包**：同一标的在前 `pack_bars` 根内不重复开仓（保证引擎里不出现"加仓"与孤儿仓）

## 为什么这个形状能配 10x
1. **亏损有界且极短**：止损 50bp，且通常 1~5 根就解（实测 N=10 与 N=60 结果逐位相同 ⇒ 从不靠超时）；
2. **单根 bar 跨越强平线的概率趋近 0**：需要一根 5m 从"未破 0.5% 止损"直接跳到 −9.6%；
3. **单笔期望为正且显著**：n=1175、净 **+23.9bp**（成本 12bp）、训练段 +29.8 / **样本外 +18.0**、**tday 3.04**。

## 实测（5m × 13 只 × 2024-01~2026-10，真实资金费；完整矩阵 `_matrix_bracket.csv`）
| 配置 | 总收益 | 夏普 | 回撤 | **强平** | 笔数 |
|:--|--:|--:|--:|--:|--:|
| 10x / 无过滤 / 引擎缺省成本（吃单） | −13.70% | −0.50 | 14.33% | **14** | 1,760 |
| 10x / **过滤3%** / 引擎缺省成本 | +1.78% | 0.24 | 3.09% | **1** | 666 |
| 10x / **过滤3%** / 挂单进（6bp 往返） | **+7.50%** | 0.94 | 2.47% | 1 | 666 |
| 10x / **过滤3.5%** / 挂单进 | **+10.41%** | 0.93 | 4.30% | 2 | 958 |
| 10x / 过滤3.5% / 全挂单（4bp） | **+12.01%** | **1.06** | 4.19% | 2 | 958 |
| **10x / 双向**（`enable_short=True`）/ 缺省成本 | **−31.38%** | −1.17 | 32.04% | 17 | 3,004 |
| 1x / 过滤3.5% / 全挂单（同名义对照） | +9.08% | 1.47 | 2.33% | 0 | 958 |

**样本外 1 年（2025-10~2026-10）**：过滤3% + 挂单进 = **+4.28%（夏普 1.13）**；过滤3.5% + 挂单进 = +3.30%；
缺省成本下 = +1.22% / −0.97%。

**研究聚合（5m，按日聚类，成本 12bp）**：108 组配置里 **18 组两段同号为正、16 组 |tday|≥2**，
全部是"单根 5m 跌 2%" × TP/SL 组合；最好一组 n=1175、净 **+23.9bp/笔**、训练 +29.8 / **样本外 +18.0**、**tday 3.04**。

## 2026-10-07 晚：**布林带作为过滤器**（用户建议 → 实测有效）
思路：固定 2% 门槛在不同标的上含义不同（BTC 的 2% ≠ 小币的 2%），布林带是**按波动率归一化**的偏离。
实测（出场口径完全一致：括号 TP+100/SL−50/≤10 根，成本 12bp，5m × 13 只 × 2.75 年）：

| 触发 | n | 净@12bp | 胜率 | 训练段 | **样本外** | **tday** | 笔/天 |
|:--|--:|--:|--:|--:|--:|--:|--:|
| 固定 2%（原基线） | 1,246 | +19.3bp | 59.8% | +29.9 | +9.2 | 3.02 | 1.24 |
| **纯布林带 w=20 k=2** | **134,270** | **−11.0bp** | 39.2% | −10.7 | −11.3 | **−18.7** | **133** |
| 纯布林带 w=60 k=2.5 | 70,831 | −11.2bp | 39.7% | −10.9 | −11.4 | −4.1 | 70 |
| 纯布林带 w=120 k=3 | 33,370 | −10.1bp | 40.4% | −10.2 | −10.0 | +6.3 | 33 |
| **布林(120,2) + 单根跌≥2%** | 659 | **+39.9bp** | 64.3% | +45.3 | **+33.2** | **4.68** | 0.65 |
| 布林(120,2.5) + 单根跌≥2% | 559 | +42.4bp | 64.8% | +49.4 | +33.1 | 4.44 | 0.56 |
| 布林(60,2) + 单根跌≥2% | 691 | +36.9bp | 64.3% | +43.4 | +28.8 | 4.41 | 0.69 |
| 布林(120,2) + 单根跌≥1.5% | 1,440 | +22.1bp | 59.6% | +28.0 | +15.7 | 4.26 | 1.43 |

🔴 **两条硬结论**：
1. **纯布林带触发没有 edge**：净收益 ≈ **恰好等于 −成本**（毛 edge = 0）、一天 33~133 次、胜率仅 40%、
   逐格 tday 为负。⇒ **edge 在"绝对错位"（强平瀑布），不在"相对均线的偏离"**。
2. **作为过滤器有显著增量**：`收盘 ≤ MA₁₂₀ − 2σ` **且** 单根跌 ≥2% ⇒ 单笔净收益 **+19.3 → +39.9bp**、
   胜率 59.8% → 64.3%、**样本外 +9.2 → +33.2bp**、tday 3.02 → **4.68**；且 w∈{60,120}×k∈{2,2.5} 是**平原**。
   ⚠️ 代价是**笔数减半**（1.24 → 0.65 笔/天）—— 它挑的是"更深的错位"，所以更少更准。

**引擎官方口径（10x / 缺省吃单成本）**：
| | 总收益 | 年化 | 夏普 | 回撤 | 胜率 | 强平 | 基准 |
|:--|--:|--:|--:|--:|--:|--:|--:|
| 加布林前 | +2.26% | +0.85% | 0.31 | 3.06% | 56.6% | 1 | −5.27% |
| **加布林后（默认）** | **+6.91%** | **+2.43%** | **1.56** | **0.82%** | 67.1% | **0** | −5.27% |
| **样本外 1 年（加布林后）** | **+4.02%** | **+3.93%** | **1.97** | 0.65% | 68.9% | 0 | **−46.08%** |
⇒ 收益 3×、夏普 5×、回撤 1/4、强平归零；样本外那年市场等权 **−46%**。

## 🟢 出场机制优化（2026-10-07 晚，用户要求"按 K 线最高值定止盈"）—— **去掉止盈，收益 2.8×**

先统计**每笔窗口内最高价涨幅（MFE）**（入场=次根开盘，窗口=引擎扫描窗 bars[trig+1 .. trig+hold]）：

| 窗口 | MFE p10 | p25 | **中位** | p75 | p90 | 最低价 MAE 中位 |
|:--|--:|--:|--:|--:|--:|--:|
| 1 根（5 分钟） | 35bp | 65 | **102bp** | 144 | 201 | −37bp |
| 3 根（15 分钟） | 52 | 101 | **142bp** | 211 | 304 | −53bp |
| 6 根（30 分钟） | 62 | 115 | **169bp** | 275 | 379 | −72bp |
| 10 根（50 分钟） | 78 | 122 | **202bp** | 336 | 431 | **−98bp** |
| 20 根（100 分钟） | 94 | 150 | **223bp** | 392 | 534 | −131bp |
| 40 根（200 分钟） | 117 | 180 | **306bp** | 463 | 708 | −155bp |

🔴 **两条硬结论**：
1. **止盈 +100bp 卡在最常见涨幅上**（5 分钟窗口的 MFE 中位就是 +102bp）⇒ 一碰就跑，还因为"次根开盘成交"
   把插针还给对手。**取消止盈后 +6.91% → +16.77%（持10）/ +22.39%（持40，无止损）**。
2. **−50bp 止损被反复扫掉**：10 根窗口内**最低价中位 −98bp**，止损线在它的上方 ⇒ 去括号能多赚 59bp/笔。
   改成 **3% 灾备止损**只砍尾部：无止损 +22.39%/6 次强平 → SL3% **+18.12%/3 次强平**。

**引擎实测出场阶梯**（10x / 缺省吃单成本 / 2.75 年 / 13 只）：
| 出场 | 总收益 | 夏普 | 回撤 | 强平 |
|:--|--:|--:|--:|--:|
| 括号 TP1.0/SL0.5/持10（原默认） | +6.91% | 1.56 | 0.82% | 0 |
| TP1.5/SL0.5/持10 | +8.58% | 1.54 | 1.12% | 0 |
| 纯时间 持10 | +16.77% | 1.51 | 3.19% | 3 |
| 纯时间 持20 | +17.74% | 1.49 | 3.41% | 3 |
| 纯时间 持40 | +22.39% | 1.43 | 3.72% | 6 |
| **无TP/SL3%/持40（新默认）** | **+19.50%** | **1.36** | 3.52% | 3 |

**官方 CLI 口径（新默认）**：全样本 **+19.50% / 年化 +6.57% / 夏普 1.36 / 回撤 3.52%**（基准 −5.27%）；
**样本外 1 年 +13.76% / 年化 +12.91% / 夏普 2.67 / 回撤 2.34% / 胜率 72.6%**（同期等权 **−46.08%**）。
`min_gap_bars` 在长持有下已不重要（0/6/12/24/40 → 19.50/18.12/18.12/18.03/18.57%），新默认 0。

## 🔴 逐笔核查（2026-10-07 晚，用户质疑"买卖价几乎一样"）—— 质疑成立
5 个 run 的 trades.json 逐笔重建：**76% 的交易只持 1 根（5 分钟）**（无布林 253/332、布林 123/161），
实现价差中位 **+19.0bp（无布林）/ +58.9bp（布林）**，而设计止盈是 **+100bp**；|价差|<50bp 的占 26~29%。
**机理**：入场那根就是"急跌后"的暴力 bar，**TP/SL 通常在这一根内被触及**；成交口径是"决策在 T → 成交在 T+1 开盘"，
于是出场落在入场后 1 根，且成交价是**次根开盘**而非触价 ⇒ 插针常被还回去。
**括号到底值多少**（同信号只改持有上限）：布林+括号 +6.91% / 布林+只持1根 +5.70% / 无布林+括号 +2.26% /
无布林+只持1根 +1.11% ⇒ **括号只值 +1.21pp**，策略实质是"1 根交易"。
**贡献排序：暴力 bar 过滤（10x 生死线）> 布林过滤（+4.65pp）> 括号（+1.21pp）**。
⚠️ **无 bug**：逐笔 P&L 与研究口径一致（引擎 +15.5 vs 研究 +19.3bp；布林 +35.4 vs +39.9bp）。
**净值波动小是算术**：单仓名义 = 权益 15% ⇒ 价格动 1% 只动权益 0.15%；1007 天仅 ~100~180 天有仓
⇒ 年化波动 2~2.5%，夏普 ≈1.5。要更高收益就抬 `size_fraction`（回撤线性放大）。

## 2026-10-07 晚：打包改为顺序贪心 —— **打包不是频次瓶颈**（实测打脸）
原以为"前 10 根内不重开"太保守、砍掉一半机会。改成**顺序贪心**（递归 CTE：上一笔**出场之后**
才允许新开），并扫"出场后再等 N 根"：

| `min_gap_bars` | 0 | 3 | 6 | 9 | **12（默认）** | 20 | 旧版固定 10 根窗 |
|:--|--:|--:|--:|--:|--:|--:|--:|
| 总收益（10x / 缺省成本 / 2.75 年） | +0.20% | +0.29% | −0.03% | +0.08% | **+2.26%** | +2.05% | +1.78% |
| 笔数 | 774 | 766 | 750 | 740 | 724 | 702 | 666 |

⇒ **全放开也只多 16% 笔数**（666→774）⇒ 打包从来不是瓶颈；且"第一笔之后很快再跌 2%"是
**瀑布延续、更差**，所以间隔 12~20 根是平原（比旧版略好）。官方 CLI 口径（gap=12）：
**+2.26% / 年化 +0.85% / 夏普 0.31 / 回撤 3.06% / 724 笔**。
🔴 **真正的瓶颈是信号本身**：2% 单根急跌是稀有事件 —— 13 只标的只有 **0.36 笔/天**（724 笔 / 1007 天 / 13 只）。
提频次**只能靠扩标的**（不是降门槛：108 组网格里 |tday|≥2 的配置**全部落在 2% 触发这一档**，
1%/0.5% 触发没有一组显著）。扩标的回补正在跑（60 只新标的 × 1 年 5m，见
`工作区\加密剥头皮_20261007\_new60.txt`）。

⚠️ **必须知道的结论**
- **10x 不是收益放大器，是保证金效率**：同名义敞口下 1x 与 10x 盈亏相同（10x +12.01% vs 1x +9.08% 的差
  来自名义 15% vs 10%）。收益来自名义敞口，那是加风险。
- **edge 只在挂单执行下够付成本**：缺省（吃单 17bp）与挂单（4~6bp）差 8~10pp；而框架**无法建模挂单成交概率**
  ⇒ 挂单档是**上限**。只能吃单就按缺省成本那几行读。
- **暴力 bar 过滤是 10x 的生死线**：强平来自"单根 bar 跨越 9.6%"，而触发后紧接着的暴力 bar 正是高发场景；
  过滤后强平 14 → 1~2 次。
- **空头侧无 edge（第 4 次独立证伪）**：括号空头净收益**恰好 = −成本**（毛 0）、逐格 tday −8~−22。
  `enable_short` 默认关；打开 = 按需求开出来但每次都在亏。
- **1m 不成立**：1m 括号 18 组两段同号为正但 **|tday|≥2 的 0 组**（且 1m 只有 21 只 × 3 个月）。

"""

CONFIG = {
    "name": "crypto_scalp_bracket_wide_5m",
    "freq": "5min",                      # 必须与 bars 粒度一致（crypto:5m → 5min）
    "bars": "crypto:5m",
    # ⚠️ 宽标的池：73 只（原 13 + 2026-10-07 新拉的 60）。新 60 只 5m 只有 2025-10-01 起，
    #    所以**全样本前 1.75 年只有原 13 只在交易**；要干净对照请用 20251001 起的窗口。
    "universe": ["crypto:BTCUSDT,ETHUSDT,SOLUSDT,XRPUSDT,DOGEUSDT,ZECUSDT,SUIUSDT,1000PEPEUSDT,LTCUSDT,AVAXUSDT,ADAUSDT,LINKUSDT,BNBUSDT,HYPEUSDT,TRUMPUSDT,ENAUSDT,ASTERUSDT,WIFUSDT,FARTCOINUSDT,WLDUSDT,PUMPUSDT,NEIROUSDT,RIVERUSDT,AAVEUSDT,PNUTUSDT,XPLUSDT,NEARUSDT,UNIUSDT,WLFIUSDT,XLMUSDT,BCHUSDT,TAOUSDT,PENGUUSDT,LABUSDT,MYXUSDT,1000SHIBUSDT,1000BONKUSDT,FILUSDT,DOTUSDT,HBARUSDT,ONDOUSDT,MOODENGUSDT,ARBUSDT,PAXGUSDT,APTUSDT,TIAUSDT,TRXUSDT,VIRTUALUSDT,CRVUSDT,COAIUSDT,PIPPINUSDT,KAITOUSDT,AVNTUSDT,OPUSDT,FETUSDT,ORDIUSDT,GIGGLEUSDT,ETCUSDT,HUSDT,SEIUSDT,POPCATUSDT,ACTUSDT,INJUSDT,LDOUSDT,EIGENUSDT,MOVEUSDT,GOATUSDT,GALAUSDT,1000FLOKIUSDT,JUPUSDT,0GUSDT,ETHFIUSDT"],
    "period": ["20240101", "20261004"],
    "funding": r"E:\A-data\工作区\加密剥头皮_20261007\funding_72.parquet",
    "params": {
        # ---- 信号 ----
        "w_bars": 1,            # 回看根数（5m ⇒ 1 根 = 5 分钟）
        "drop_thr": 0.02,       # 做多触发：近 w 根跌 ≥2%（=200bp）
        "pump_thr": 0.02,       # 做空触发：近 w 根涨 ≥2%
        "enable_short": False,  # ⚠️ 空头侧实测无 edge（毛 0），默认关；打开只为满足"双向"
        # ---- 括号 ----
        "tp": 0.0,              # 🔴 **不设止盈**（2026-10-07 出场优化）：实测这些交易的窗口内最高价涨幅
                                # 中位是 5 分钟 +102bp / 50 分钟 +202bp，而止盈 +100bp 卡在最常见涨幅上
                                # ⇒ 一碰就跑、还把插针还给对手。取消止盈后 2.75 年 +6.91% → +16.77%（持10）
                                # 或 +22.39%（持40）。设 >0 即恢复括号止盈。
        "sl": 0.03,             # 灾备止损 3%（10x 强平线 ~9.6%）：实测 10 根窗口内最低价中位 −98bp
                                # ⇒ 原 −50bp 止损被反复扫掉（去括号 +59bp/笔）。3% 只砍尾部：
                                # 无止损 +22.39%/6 次强平 → SL3% +18.12%/3 次强平。
        "hold_bars": 40,        # 最长持有 40 根（200 分钟）；实测 10/20/40 根 = +16.77%/+17.74%/+22.39%
        "pack_bars": 10,        # 【已弃用】旧版固定打包窗；现由 min_gap_bars 的顺序打包取代
        "min_gap_bars": 0,     # 顺序打包：上一笔**出场之后**再等 N 根才允许新开仓。
                                # 实测（10x/缺省成本/2.75 年）：0 根 +0.20% / 6 根 −0.03% / **12 根 +2.26%** / 20 根 +2.05% /
                                # 旧版固定 10 根窗 +1.78% ⇒ 12~20 是平原；全放开只多 16% 笔数
                                # ⇒ **打包从来不是频次瓶颈**，瓶颈是信号本身（2% 单根急跌是稀有事件）
        "max_bar_range": 0.03,  # 0=不过滤；>0 ⇒ 触发那根自身振幅 (high-low)/open 超过它就不做
                                # （10x 强平来自"单根 bar 跨越 9.6%"，暴力 bar 入场正是高发场景；
                                #   实测 14 次强平 → 1~2 次；0.025/0.03/0.035 是平原，0.03 样本外更好）
        "bb_w": 120,            # 布林带窗口（5m ⇒ 120 根 = 10 小时）
        "bb_k": 2.0,            # 布林带倍数；**>0 = 启用"收盘 ≤ MA−kσ"过滤**，0 = 关闭。
                                # ⚠️ 只作**过滤器**：实测纯布林带触发毛 edge=0、一天 33~133 次、胜率 40%；
                                #    叠加在"单根急跌"之上才有增量（样本外 +9.2 → +15.7bp、tday 3.02 → 4.26）
        "trade_start": "2024-01-01",
        # ---- 仓位与杠杆 ----
        "size_fraction": 0.015,  # 单仓**保证金** = 可用现金 × 1.5%；10x ⇒ 名义 15%
        "max_positions": 6,
        "leverage": 10.0,
    },
}

REQUIRES = {"fields": [], "warmup_bars": 0}


def signals(ctx):
    r"""括号信号 → **稀疏边沿行**（每笔两条：触发 bar=±1、出场 bar=0），全 SQL。

    🔴 全 SQL 的原因：策略函数在受限命名空间执行（无 `__import__`），碰 pandas 对象即炸。
    防前视：`r` 只用 `lag(close, w)`；括号扫描用持有窗内 bar 的 high/low，但**只用于决定
    "在哪一根发出平仓决策"**，成交价一律由引擎按那根的**次根开盘**撮合。
    """
    p = CONFIG["params"]
    w = int(p["w_bars"]); hold = int(p["hold_bars"]); pack = int(p.get("pack_bars", hold))
    drop_thr = float(p["drop_thr"]); pump_thr = float(p["pump_thr"])
    tp = float(p["tp"]); sl = float(p["sl"])
    start = str(p["trade_start"])
    mbr = float(p.get("max_bar_range", 0.0))
    gap = int(p.get("min_gap_bars", 0))
    gap_min = gap * 5                     # bars -> minutes（本策略固定 5m 粒度）
    short_on = "TRUE" if p.get("enable_short", False) else "FALSE"
    if w < 1 or hold < 1 or pack < 1:
        raise ValueError(f"w_bars/hold_bars/pack_bars 须 >=1，得到 {w}/{hold}/{pack}")
    if gap < 0:
        raise ValueError(f"min_gap_bars 须 >=0，得到 {gap}")
    if not (0 <= tp < 0.5) or not (0 < sl < 0.5):
        raise ValueError(f"tp 须在 [0, 0.5)（**0 = 不设止盈**），sl 须在 (0, 0.5)，得到 {tp}/{sl}")
    tp_on = "TRUE" if tp > 0 else "FALSE"   # tp=0 ⇒ 关掉止盈分支（只靠时间出场 + 灾备止损）
    if sl >= 0.09:
        raise ValueError(f"sl={sl} 太接近 10x 强平线（~9.6%），请 <=0.08")

    # 别名一律独特：框架会把本 SQL 包成 `FROM ({sql}) s`
    # 布林带过滤（2026-10-07 加）：**只作过滤器、不作触发器** —— 实测纯布林带触发
    # （收盘 < MA−kσ）净收益 ≈ 恰好 −成本（毛 edge = 0）、一天 33~133 次、胜率 40%；
    # 叠加在"单根急跌"之上才有增量（样本外 +9.2bp → +15.7bp、tday 3.02 → 4.26）。
    bb_w = int(p.get("bb_w", 120))
    bb_k = float(p.get("bb_k", 2.0))
    bb_on = bb_k > 0 and bb_w > 1
    bb_cols = ""
    bb_cond = "TRUE"
    if bb_on:
        bb_cols = (f""",
             avg(close) OVER (PARTITION BY ts_code ORDER BY time
                 ROWS BETWEEN {bb_w - 1} PRECEDING AND CURRENT ROW) AS ma_bb,
             stddev_samp(close) OVER (PARTITION BY ts_code ORDER BY time
                 ROWS BETWEEN {bb_w - 1} PRECEDING AND CURRENT ROW) AS sd_bb""")
        bb_cond = f"(sd_bb > 0 AND close <= ma_bb - {bb_k} * sd_bb)"
    sel = f"""
    WITH RECURSIVE base AS (
      SELECT ts_code, time, open, high, low, close,
             close / lag(close, {w}) OVER win - 1.0 AS r,
             lead(open, 1) OVER win AS entry_px,
             lead(time, {hold}) OVER win AS exit_time{bb_cols}
      FROM bars
      WINDOW win AS (PARTITION BY ts_code ORDER BY time)
    ), cand AS (
      -- 候选触发（**先不做打包**）：只筛触发、入场价、最长持有窗、暴力 bar 与布林带过滤
      SELECT ts_code, time AS trig_time, entry_px, exit_time,
             CASE WHEN r <= -{drop_thr} THEN 'long' ELSE 'short' END AS side
      FROM base
      WHERE (r <= -{drop_thr} OR ({short_on} AND r >= {pump_thr}))
        AND ({bb_cond})
        AND entry_px IS NOT NULL AND exit_time IS NOT NULL
        AND time >= TIMESTAMP '{start}'
        AND ({'TRUE' if mbr <= 0 else f"(high - low) / nullif(open, 0) <= {mbr}"})
    ), scan AS (
      -- 括号扫描：每候选 × 持有窗内 bar（<= hold 根），分别取止盈/止损**首次**击穿时刻
      -- 🔴 镜像对称（2026-10-07 修）：hit_tp_up = 多头止盈 / **空头止损**（止损分支始终有效）；
      --    hit_tp_dn = 多头止损 / **空头止盈**（止盈分支受 tp_on 门控，否则 tp=0 时空头一进场就"止盈"）
      SELECT ck.ts_code, ck.trig_time, ck.exit_time, ck.entry_px, ck.side, bb.time AS bar_time,
             CASE WHEN ck.side = 'long' THEN ({tp_on} AND bb.high >= ck.entry_px * (1 + {tp}))
                  ELSE bb.high >= ck.entry_px * (1 + {sl}) END AS hit_tp_up,
             CASE WHEN ck.side = 'long' THEN bb.low <= ck.entry_px * (1 - {sl})
                  ELSE ({tp_on} AND bb.low <= ck.entry_px * (1 - {tp})) END AS hit_tp_dn
      FROM cand ck
      JOIN bars bb ON bb.ts_code = ck.ts_code AND bb.time > ck.trig_time
                  AND bb.time <= ck.exit_time
    ), agg AS (
      SELECT ts_code, trig_time, side, entry_px, exit_time,
             min(CASE WHEN hit_tp_up THEN bar_time END) AS t_up,
             min(CASE WHEN hit_tp_dn THEN bar_time END) AS t_dn
      FROM scan GROUP BY ts_code, trig_time, side, entry_px, exit_time
    ), solved AS (
      -- 🔴 同根双触一律**取亏损**（保守）：多头亏在 t_dn(止损)、空头亏在 t_up(止损)
      SELECT ts_code, trig_time, side,
             CASE WHEN side = 'long' THEN
                    CASE WHEN t_dn IS NOT NULL AND (t_up IS NULL OR t_dn <= t_up) THEN t_dn
                         WHEN t_up IS NOT NULL THEN t_up ELSE exit_time END
                  ELSE
                    CASE WHEN t_up IS NOT NULL AND (t_dn IS NULL OR t_up <= t_dn) THEN t_up
                         WHEN t_dn IS NOT NULL THEN t_dn ELSE exit_time END
             END AS ex_time
      FROM agg
    ), numbered AS (
      SELECT *, row_number() OVER (PARTITION BY ts_code ORDER BY trig_time) AS rn FROM solved
    ), walk AS (
      -- 🔴 **顺序贪心打包**（2026-10-07 改）：候选按时间走，只有当它的触发时刻**晚于
      -- 上一笔的出场成交 bar** 时才保留 ⇒ 不重叠、也不浪费机会。
      -- 旧版用"前 pack_bars 根内不开新仓"的固定窗，实测把机会砍掉一半
      -- （研究口径 1.17 笔/天 vs 引擎 0.48 笔/天），且仍要靠 pack_bars 猜窗口。
      SELECT ts_code, rn, trig_time, side, ex_time, ex_time AS last_exit, TRUE AS kept
      FROM numbered WHERE rn = 1
      UNION ALL
      SELECT n.ts_code, n.rn, n.trig_time, n.side, n.ex_time,
             CASE WHEN n.trig_time > w.last_exit + INTERVAL '{gap_min} minute'
                  THEN n.ex_time ELSE w.last_exit END,
             (n.trig_time > w.last_exit + INTERVAL '{gap_min} minute')
      FROM walk w JOIN numbered n ON n.ts_code = w.ts_code AND n.rn = w.rn + 1
    ), final_rows AS (
      SELECT ts_code, trig_time, side, ex_time FROM walk WHERE kept
    )"""
    q = sel + """
    -- 稀疏边沿：开仓行（±1）与平仓行（0）各一条；每标的补一条起始 0 行防首行 prev=NULL
    SELECT ts_code, trig_time AS time,
           CASE WHEN side = 'long' THEN 1 ELSE -1 END AS signal FROM final_rows
    UNION ALL
    SELECT ts_code, ex_time AS time, 0 AS signal FROM final_rows
    UNION ALL
    SELECT ts_code, min(time) AS time, 0 AS signal FROM bars GROUP BY ts_code
    """
    return ctx.sql_signal(q)
