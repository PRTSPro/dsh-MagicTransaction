# -*- coding: utf-8 -*-
r"""crypto_trend_daily_v3 —— 定稿候选（2026-10-23）

## 2026-10-23 的**仓位/杠杆口径迁移**（老板令：「引擎变了，系列策略要对应改，尤其杠杆和仓位资金」）

引擎在 10-22/23 换了三件与"钱"直接相关的能力，本文件已迁到新口径（**交易决策一字未改**）：

  · `weight` = **目标名义/权益**（契约 v7）—— 取代旧 `frac`（保证金占可用现金）
  · `--weight-rebalance`（双向：目标下移**减仓**）+ `--rebalance-tol`（死区）
  · ~~`--notional-lev`（目标名义倍数）~~ —— 🔴 **2026-11-02 已移除**（老板裁决 A：它名字带
    "lev" 却不是杠杆，是 `weight` 的乘数）。本策略当时取值恒 `1.0` ⇒ **删键行为零变化**
    （`× 1.0` 在 IEEE754 下逐位恒等）；要放大名义直接抬 `weight`，或 `frac` + `leverage`。
  · 引擎缺省同时换成：taker 4bp / 强平费 2% / 币安 10 档 / 逐标的杠杆档位 + 下单过滤器

仓位表达式（详见 `_signal_sql` 的 docstring）：
    weight_i = Wg_i / max(ΣWg, 1)      ⇒ **Σweight ≤ 1 恒成立**（永远不会因 weight 越界拒单）
    真实敞口 = min(ΣWg, 1)             # 与旧口径实际风险同档（2026-11-05：原式还乘了个
                                       #  恒 1.0 的 notional_lev，删键后化简成这个形态）

参数：`sizing_mode`（weight / frac 旧口径，历史 run 复现用）·
`weight_rebalance` · `rebalance_tol` · `lev`（每笔杠杆 = 保证金效率，与敞口正交）。

读数（同引擎同成本 taker4/maker2/滑点5bp/强平费2%/币安档位全开/funding=live，100k USD）：

| 口径 | IS 2024-02~2025-10 | OOS 2025-11~2026-10 |
|:--|:--|:--|
| 新 weight + 再平衡 tol=1%（**缺省**） | +75.19% / 夏普 0.959 / MDD 26.54% | — |
| 新 weight 无再平衡（nlev=1） | +37.55% / 0.737 / 24.44% | +167.31% / 2.283 / 21.48% |
| 旧 frac（历史基线） | +126.18% / 1.425 / 24.12% | +334.08% / 2.754 / 20.17% |

🔴 **旧 frac 的高读数不能当基准**：它的 `runsum` 分母在"已投敞口接近 1"时把后续标的仓位放大到
20×，再由"现金不足拒单"截断 ⇒ 实际是**按 ts_code 字母序先到先得**（实测第一笔 SOL 建到
**52% 权益**，而设计是 20 只各 ~5%）。那是 `weight` 协议落地前的权宜补丁，**不可控、不可复现**。
详见 `工作区\加密趋势权重_20261023\报告_仓位杠杆口径_20261023.md` 与加密域 doc §29。

## 其余（相对 v1 原版）

= v1 原版（apps/strategy/examples/crypto/crypto_trend_daily.py，未改动）+ 一项数据口径修复：
  · bars_warmup_bars=260  => 消掉 IS 段前 104 天空转（首笔成交 2024-05-15 -> 2024-02-02）
  · exclude_symbols=["JUPUSDT"] => 其资金费源侧首笔晚 28h（物理不可补），预热后会被资金费守卫拒跑

历史读数（旧 frac 口径 + taker5bp，**口径已变，仅存档**）：
  IS  20240201-20251031: +125.45% / 夏普 1.4071 / MDD 22.28%
  OOS 20251101-20261018: +263.61% / 夏普 2.5509 / MDD 16.45%

不改交易决策：预热根数 200/260/300/400 四档，窗口口径夏普/MDD/收益完全相同。

## 合格线判读（老板三条线：夏普≥1.00 / MDD≥−20.41% / alpha≥+12.57%）

**新口径不合格**：夏普 0.959（再平衡版）/ 0.737、MDD 26.54% / 24.44%；**alpha 尚未计算**。
试图用 `notional_lev=1.74` 提杠杆救收益 ⇒ +7pp 收益 / **+8.9pp 回撤**（只会更不合格）。
（历史记录：该键已于 2026-11-02 移除，不可再用 —— 现在的等价写法是抬 `weight` 或 `frac`+`leverage`。）
待办（未做）：再平衡死区扫描（0.02/0.05）、alpha 计算、窗口敏感性复核。

## 🔴 2026-10-31 定稿候选（生产模式）：开 `target_portfolio` + vol_target 0.30 → 0.16

**起因**：本文件此前在 `weight` 口径下读数 `0.959 / MDD 26.54%`（不合格），
但那次 run 的 `crypto.exposure` 报 **下单兑现率 0.121 / status=unusable** ——
引擎按"目标方向协议逐笔补仓"表达不了"每日重设目标组合"（DEF-20261023-03），
**读数本身不可用**，不是策略能力问题。引擎 2026-10-27 已实现 `--target-portfolio`（账本口径），
`pipeline.py` 已接线（三档：pl > CONFIG 顶层 > CONFIG.params）。

**改法**：`params.target_portfolio=True` + `vol_target 0.30→0.16`（交易决策一字未改）。

| 口径（2024-02-01~2026-10-18，taker 5bp/maker/滑点5bp/真实资金费/币安档位+过滤器全开） | 夏普 | MDD | 收益 | alpha vs 主流层6币成交额加权 |
|:--|--:|--:|--:|--:|
| 旧 weight 口径（未开 target_portfolio，兑现率 0.121） | 1.2754 | 26.77% | +243.9% | — （**不可用**）|
| 开 target_portfolio，vol_target 0.30 | 1.2414 | 27.97% | +231.3% | — |
| **定稿候选 vol_target 0.16** | **1.2443** | **16.71%** | **+118.0%** | **+35.6%**（beta −0.112）|

分段：IS 2024-02~2025-10 **夏普 0.926** / MDD 16.71% / alpha +30.8%；
OOS 2025-11~2026-10 夏普 1.872 / MDD 11.71% / alpha +42.2%。
分年：2024 +25.0% / 2025 +33.4% / 2026 +40.0%。
几何超额 +14.8pp（策略 33.3% vs 基线 18.5%），但 IR ≈ −0.01（跟踪误差大，稳定性差）。
与在役 `crypto_magic_r1` 日收益相关 **−0.178**（<0.3，独立源）。
兑现率 0.7214 / status=ok（较 0.121 质的改善）。

⚠️ **IS 段夏普 0.926 < 1.00**：全窗口径三线全过，分段口径 IS 不过。这一条必须写进 NOTES 与交付报告。
⚠️ **历史 run 复现**：旧读数用 `--params '{"target_portfolio": false, "vol_target": 0.30}'` 覆盖即可逐位复现。


## 🔴 2026-10-31 第二轮（交易记录分析驱动）：rebalance_tol 0.01 → 0.10，vol_target 0.16 → 0.12

**分析结论（`工作区\加密做空方法论_20261031\\`，8538 笔配对）**：
- **持有 ≤7 天的仓位合计净亏 −78,749**（占笔数 62%），持有 ≥14 天的仓位合计 **+187,514** ⇒ 短线仓位是噪音；
- 捕获率中位为负（long −32%、short −16%）⇒ 开仓后 1-3 天多数是逆风；
- 多头腿贡献 **+75,825（70%）**、空头腿 **+32,539（30%）**。

**改法**：把调仓死区从 1% 放到 **10% 权益**（increase 次数 5198 → 2970，−43%），同时把波动目标从 0.16 降到 0.12 把放大的回撤压回线内。

| 口径 | 夏普 | MDD | 收益 | alpha | 12M 滚动夏普 min |
|:--|--:|--:|--:|--:|--:|
| 第一轮定稿（tol 0.01 / vt 0.16） | 1.2443 | 16.71% | +118.0% | +35.6% | 0.44 |
| **第二轮定稿（tol 0.10 / vt 0.12）** | **1.380** | **18.32%** | **+160.0%** | **+40.9%** | **0.50** |
| 对照：tol 0.10 / vt 0.16（不提波动） | 1.293 | 23.67% | +185.8% | +47.7% | 0.55 |
| 对照：tol 0.10 / vt 0.10 | 1.301 | 15.52% | +119.2% | +32.9% | 0.37 |

分段：IS 2024-02~2025-10 夏普 **0.994**（差 0.006 未破 1.00）/ MDD 18.32% / alpha +28.6%；
OOS 2025-11~2026-10 夏普 1.999 / MDD 10.13% / alpha +50.6%。
与 `crypto_magic_r1` 相关 **−0.122**；兑现率 0.6574 / status=ok。

**持仓数压缩（老板令：压到 10 以内）—— 实测做不到，记录在此**：
| top_n | 夏普 | MDD | 收益 | 12M 滚动夏普 min |
|--:|--:|--:|--:|--:|
| 20（保持） | 1.380 | 18.32% | +160.0% | 0.50 |
| 15 | 1.056 | 19.51% | +85.9% | 0.21 |
| 12 | 0.772 | 21.60% | +52.1% | **−0.19** |
| 10 | 0.816 | 27.93% | +54.5% | — |
| 10 + vt 0.10（硬压 MDD） | 0.770 | 19.13% | +32.3% | — |

⇒ **能过三线的极限是 15 只；10 只时 alpha 与夏普同时破线**（趋势策略的 alpha 来自广度，见 `crypto_trend_daily` 的 C4 结论）。

crypto_trend_daily.py — 加密永续「日线趋势跟踪」策略（多空双向 · 波动率目标仓位）

研发 2026-10-16 · 生产模式。研究记录：工作区\加密趋势跟踪_20261016\（scan1~scan7 + NOTES）。

一句话：**在每个 UTC 日按流动性取前 N 只永续，用多窗口时间序列动量投票决定做多/做空，
按组合已实现波动率缩放总敞口，日频调仓、无止损。**

设计要点（全部有实测依据，见 NOTES）：
  1. **日线**（crypto:1d）：1d 是本库唯一跨 regime 的周期（2019-09-08 起 2596 天）；
     1h 只有 745 天、15m 只有 381 天 ⇒ 不足以承载趋势跟踪。
  2. **多空双向**：单做空在 1m~5m 已被独立证伪（见 examples\crypto\README），
     但**日线级别**的时序动量空头腿在熊市段提供保护（实测 2022 年 ls 版 +3.0% vs
     long-only −47.7% vs BTC −65.2%）。
  3. **多窗口投票**：单窗口 sign 的参数面是**锯齿**（L=20 夏普 0.414 vs L=25 0.718），
     5 窗口投票把它摊平（L 从 15 到 40 全在 0.63~0.93）。
  4. **波动率目标**：组合已实现波动率缩放到目标（缺省 0.30 年化，上限 3x）——
     实测把夏普从 0.64 抬到 0.81、回撤从 −54.6% 压到 −37.6%。
  5. **无止损/无止盈**：与 crypto_short_vol15m 同结论 —— 止损止盈砍掉右尾。

风险口径：
  · 信号 = 目标方向（加密域：buy=持多 / sell=持空），引擎自管状态机
  · 无止损；仓位 = **目标权重**（weight 协议，vol target），杠杆 lev=1 且与敞口正交
  · 出场仅由信号翻转驱动（趋势反转 ⇒ 目标反向）
"""

# 🔴 宇宙 = **全库**（`crypto:ALL`），不是手写清单 —— 这是**设计口径的一部分**，不是省事。
#    为什么（2026-10-16 开发模式实测，NOTES §20）：策略 SQL 的选池是
#    `row_number() OVER (PARTITION BY time ORDER BY amt20 DESC)` ⇒ **前 top_n 名**，
#    而排名的分母 = **数据宇宙**（引擎只物化 `universe` 声明的码）。
#    · 原先用手写 175 只清单 ⇒ 重排日「前 20 名」在这 175 只里取，
#      实测**入选 170/175**（清单里每一只都排得进前 20）⇒ 引擎实际持 50 只（槽位上限）、
#      敞口 0.37x（设计 1x）⇒ 引擎读数与研究层（全库 528 只里取前 50）**不同分母、不可比**；
#    · 改全库后两个分母一致。研究结论与引擎读数的比较自此成立。
#    ⚠️ 手写清单**不是**投资判断，只是当年的数据可用性筛选（见 DEF-20261016-06：那时
#    `crypto:ALL` 因非 ASCII 符号让 universe 整串失配、跑不了；该缺陷已修）。
#    📌 **2026-10-27 复测（DEF-20261016-11 关单证据）**：全库口径下上面那两条症状都**不再出现**
#       （窗口 20231101-20261015，物化 527 码）：重排日入选数 **19/20/20**（中位/p90/max，= top_n）、
#       引擎实际敞口 / 决策层 Σweight = **1.002（均值）/ 1.017（中位）**、`max-positions=50` 拒单 **0** 条。
#       ⇒ 「入选 170/175、敞口 0.37x」是 **`in_pool` forward-fill 单调累积**（DEF-20261016-12 已修）
#       + `frac` 时代逐笔现金扣减/槽位上限的产物，**不是 universe 大小造成的**：只把手写 175 只清单
#       塞回去，入选数仍是 20/20/20、敞口比 1.004（实测）。把 forward-fill 回退才复现 83/124/**140**。
#       证据与脚本：`工作区\缺陷清零_20261027\parity`（`报告_DEF-20261016-11.md`）。
UNIVERSE = "crypto:ALL"

CONFIG = {
    "name": "crypto_trend_daily_v3",
    "market": "crypto",
    "freq": "day",
    "bars": "crypto:1d",
    # ★ 实盘监测专用标的清单（2026-11-12，老板拍板：策略侧显式列表、回测仍走 crypto:ALL）
    #   口径 = daily_universe(2026-10-31, is_tradable) ∩ kline(1d, <=2026-11-11) 全历史 >= 210 根
    #          ∩ Binance 主网 exchangeInfo(status=TRADING) − params.exclude_symbols(JUPUSDT)
    #          ⇒ 498 只；生成/复核脚本 = 工作区\仪表台_实盘启动_20261112\_gen_live_symbols.py。
    #   未纳入 16 只上市不足 210 根的新币（GRVT/DATAIP/GRAM/CAP/O/ARX/RE/BTW/ZEST/SLX/CTR/
    #   PHAROS/STAR/BILL/AIGENSYN/OPG），等日线攒够 210 根后重跑脚本替换；
    #   7 只主网已 SETTLING（EPIC/PUMPBTC/1000000BOB/PTB/MITO/VELODROME/PROMPT）也已剔除。
    #   ⚠️ 新上架/下架不会自动同步；维护 = 重跑脚本 → 替换本串。
    "live": {
        "symbols": 'crypto:BTCUSDT,ETHUSDT,ZECUSDT,SOLUSDT,NEARUSDT,XRPUSDT,HYPEUSDT,DOGEUSDT,STRKUSDT,WLDUSDT,BNBUSDT,QUSDT,ENAUSDT,1000PEPEUSDT,SUIUSDT,PUMPUSDT,IRYSUSDT,UNIUSDT,AGTUSDT,ADAUSDT,FILUSDT,JCTUSDT,TIAUSDT,AVAXUSDT,QNTUSDT,TAOUSDT,MAGICUSDT,LINKUSDT,龙虾USDT,INJUSDT,RLCUSDT,GTCUSDT,ONDOUSDT,DOODUSDT,BRUSDT,ARBUSDT,USUSDT,AAVEUSDT,OGNUSDT,IOSTUSDT,WUSDT,BCHUSDT,TRUMPUSDT,LTCUSDT,WALUSDT,PAXGUSDT,BATUSDT,AKEUSDT,XMRUSDT,APRUSDT,DOTUSDT,SANDUSDT,ZROUSDT,AINUSDT,LITUSDT,METUSDT,APTUSDT,FETUSDT,ERAUSDT,PENGUUSDT,MAGMAUSDT,SUSDT,OPUSDT,ZEREBROUSDT,ICNTUSDT,KAIAUSDT,RSRUSDT,XLMUSDT,ASTERUSDT,LUMIAUSDT,HBARUSDT,XAUTUSDT,PYTHUSDT,VVVUSDT,BMTUSDT,TRXUSDT,CHIPUSDT,CRVUSDT,XPLUSDT,AEROUSDT,DASHUSDT,AVAUSDT,ATOMUSDT,CFXUSDT,SIRENUSDT,ALTUSDT,ZKUSDT,1000SHIBUSDT,USELESSUSDT,ARIAUSDT,GRASSUSDT,ICPUSDT,ETHFIUSDT,BULLAUSDT,TRUTHUSDT,NMRUSDT,RAYSOLUSDT,FARTCOINUSDT,RENDERUSDT,PHAUSDT,MUBARAKUSDT,NILUSDT,MINAUSDT,LDOUSDT,ETCUSDT,ARCUSDT,STXUSDT,WLFIUSDT,ALGOUSDT,TUSDT,SEIUSDT,EIGENUSDT,LYNUSDT,VIRTUALUSDT,ORCAUSDT,NIGHTUSDT,JTOUSDT,1000BONKUSDT,PENDLEUSDT,CKBUSDT,PROMUSDT,BOMEUSDT,WIFUSDT,LSKUSDT,MONUSDT,POLUSDT,BLURUSDT,ZAMAUSDT,MOVRUSDT,COMPUSDT,PARTIUSDT,SKLUSDT,DUSKUSDT,GALAUSDT,RIVERUSDT,LABUSDT,GRIFFAINUSDT,PLUMEUSDT,VELVETUSDT,SKYUSDT,ACEUSDT,CTSIUSDT,STBLUSDT,SENTUSDT,MORPHOUSDT,ARUSDT,ONEUSDT,CAKEUSDT,AXSUSDT,AUSDT,币安人生USDT,SOONUSDT,FLUIDUSDT,BERAUSDT,ONUSDT,HUMAUSDT,CCUSDT,ZENUSDT,COLLECTUSDT,HEMIUSDT,ARKUSDT,ORDIUSDT,SPXUSDT,BEAMXUSDT,DODOXUSDT,CTKUSDT,APEUSDT,ATHUSDT,SYNUSDT,MEGAUSDT,BTRUSDT,REZUSDT,1000RATSUSDT,PIXELUSDT,BASEDUSDT,MANAUSDT,RVNUSDT,VTHOUSDT,KMNOUSDT,IOUSDT,NXPCUSDT,API3USDT,COTIUSDT,AIAUSDT,2ZUSDT,UAIUSDT,LPTUSDT,TRBUSDT,ZILUSDT,BANKUSDT,KAITOUSDT,BIRBUSDT,GWEIUSDT,MANTAUSDT,VETUSDT,FOLKSUSDT,CHZUSDT,OPNUSDT,SYRUPUSDT,METISUSDT,GIGGLEUSDT,RUNEUSDT,0GUSDT,ATUSDT,SAGAUSDT,BEATUSDT,LAUSDT,KITEUSDT,AXLUSDT,1000FLOKIUSDT,RESOLVUSDT,ELSAUSDT,MEWUSDT,INITUSDT,CYBERUSDT,BIOUSDT,FLOCKUSDT,JASMYUSDT,4USDT,JSTUSDT,PEOPLEUSDT,TAUSDT,AIOUSDT,OPENUSDT,ESPUSDT,SOPHUSDT,CLOUSDT,EDUUSDT,NOMUSDT,ANIMEUSDT,FFUSDT,ENSUSDT,NEIROUSDT,ARPAUSDT,AKTUSDT,EGLDUSDT,ONGUSDT,IOTXUSDT,AZTECUSDT,CARVUSDT,CVXUSDT,KASUSDT,REDUSDT,C98USDT,ENSOUSDT,DEXEUSDT,KAVAUSDT,AIOTUSDT,NEOUSDT,THETAUSDT,ALLOUSDT,DYDXUSDT,SKYAIUSDT,SAFEUSDT,ARKMUSDT,1000LUNCUSDT,GPSUSDT,MASKUSDT,CFGUSDT,GMTUSDT,GUSDT,GRTUSDT,AVNTUSDT,MOODENGUSDT,IOTAUSDT,ROBOUSDT,EDGEUSDT,BLUAIUSDT,IMXUSDT,XAIUSDT,SPORTFUNUSDT,ENJUSDT,IDUSDT,DYMUSDT,XTZUSDT,SUPERUSDT,KGENUSDT,DEEPUSDT,GENIUSUSDT,ROSEUSDT,TUTUSDT,BBUSDT,ESPORTSUSDT,FORMUSDT,1000XECUSDT,XNYUSDT,EULUSDT,FLOWUSDT,STABLEUSDT,AVAAIUSDT,GOATUSDT,HOMEUSDT,MUSDT,PNUTUSDT,EDENUSDT,UBUSDT,EVAAUSDT,SOLVUSDT,TRIAUSDT,SUSHIUSDT,CYSUSDT,MYXUSDT,PIEVERSEUSDT,LINEAUSDT,STEEMUSDT,LIGHTUSDT,RONINUSDT,ALICEUSDT,MANTRAUSDT,ONTUSDT,SPKUSDT,FOGOUSDT,TAKEUSDT,SCRUSDT,SNXUSDT,USDCUSDT,GMXUSDT,BSBUSDT,MMTUSDT,RAVEUSDT,MERLUSDT,LUNA2USDT,AEVOUSDT,BLESSUSDT,ZKPUSDT,PLAYUSDT,POLYXUSDT,SAHARAUSDT,TSTUSDT,HUSDT,BABYUSDT,ACTUSDT,BIGTIMEUSDT,PIPPINUSDT,BTCDOMUSDT,HEIUSDT,MEMEUSDT,SXTUSDT,我踏马来了USDT,YGGUSDT,FIDAUSDT,UMAUSDT,COAIUSDT,WOOUSDT,MIRAUSDT,1INCHUSDT,CVCUSDT,YFIUSDT,BICOUSDT,RAREUSDT,MOVEUSDT,SKRUSDT,TURBOUSDT,CHRUSDT,POWERUSDT,DIAUSDT,PRLUSDT,PROVEUSDT,CELOUSDT,WCTUSDT,ANKRUSDT,ACHUSDT,HYPERUSDT,MTLUSDT,ZKCUSDT,TOWNSUSDT,DRIFTUSDT,HAEDALUSDT,BROCCOLI714USDT,CUSDT,HANAUSDT,CGPTUSDT,ZBTUSDT,CELRUSDT,USUALUSDT,SOMIUSDT,KERNELUSDT,MEUSDT,YBUSDT,QTUMUSDT,KOMAUSDT,GUNUSDT,BELUSDT,FRAXUSDT,ACUUSDT,TAGUSDT,TNSRUSDT,NOTUSDT,KSMUSDT,ZETAUSDT,VANAUSDT,CROSSUSDT,BRETTUSDT,AIXBTUSDT,RIFUSDT,FIGHTUSDT,XPINUSDT,ZORAUSDT,POPCATUSDT,KATUSDT,GASUSDT,TREEUSDT,MELANIAUSDT,TACUSDT,SQDUSDT,LAYERUSDT,BANDUSDT,BUSDT,INXUSDT,TWTUSDT,SPELLUSDT,BREVUSDT,BSVUSDT,FLUXUSDT,MAVUSDT,TURTLEUSDT,USTCUSDT,STOUSDT,SSVUSDT,SIGNUSDT,SPACEUSDT,1000SATSUSDT,PORTALUSDT,FUSDT,DOGSUSDT,TOSHIUSDT,ZRXUSDT,THEUSDT,XANUSDT,CHILLGUYUSDT,SWARMSUSDT,XVGUSDT,POWRUSDT,AWEUSDT,TLMUSDT,HIVEUSDT,HMSTRUSDT,ALPINEUSDT,TRADOORUSDT,AUCTIONUSDT,ILVUSDT,SHELLUSDT,B2USDT,IDOLUSDT,ASRUSDT,HOTUSDT,ASTRUSDT,BANUSDT,INUSDT,CATIUSDT,NAORISUSDT,ALLUSDT,JELLYJELLYUSDT,BANANAS31USDT,SFPUSDT,GLMUSDT,AGLDUSDT,BARDUSDT,HOLOUSDT,GUAUSDT,COOKIEUSDT,1MBABYDOGEUSDT,LISTAUSDT,WAXPUSDT,SLPUSDT,RECALLUSDT,KNCUSDT,CLANKERUSDT,COWUSDT,FHEUSDT,CETUSUSDT,OGUSDT,ALCHUSDT,BASUSDT,LQTYUSDT,MOCAUSDT,SUNUSDT,RPLUSDT,SAPIENUSDT,TAIKOUSDT,SANTOSUSDT,NEWTUSDT,SONICUSDT,WETUSDT,JOEUSDT,BANANAUSDT,ORDERUSDT,BROCCOLIF3BUSDT,TRUSTUSDT,PUNDIXUSDT,MAVIAUSDT,1000CHEEMSUSDT,1000000MOGUSDT,DOLOUSDT,XVSUSDT,BNTUSDT,ETHWUSDT,1000CATUSDT',
        "warmup_bars": 210,
    },
    "universe": [UNIVERSE],
    "period": ["20190912", "20261015"],
    "funding": "live",          # 引擎逐笔按库内真实费率结算
    "params": {
        # 池：按 20 日滚动均成交额取前 top_n，且库内 bar 数 >= min_age_bars
        # 🔴 2026-10-17 定稿（开发模式，NOTES §25）：**top_n=20**。
        #    ⚠️ 曾按"研究层扫描"改成 50 —— **那次对照被污染**：研究层的 W 是**横截面归一化**
        #    （把 |score| 摊到**全部 50 只**），池越大 ⇒ 单只权重越小 ⇒ 它"测出来"50 更好；
        #    而引擎不做横截面归一化（每只独立按 frac 建仓、只在信号为正时开仓）⇒ 两者语义不同。
        #    同码集（522 只）引擎实测（2023-11-01~2026-10-15，同成本同真实资金费）：
        #      top_n=20 VT30：+462.5% / 年化vol 44.5% / **夏普 1.528** / MDD −21.6% / 拒单 254
        #      top_n=50 VT30：+82.1%  / 年化vol 29.1% / 夏普 0.842 / MDD −29.0% / 拒单 746
        #    ⇒ 引擎里 **20 完胜 50**（收益 5.6 倍、夏普 +0.69、MDD 小 7.4pct）。缺省回到 20。
        "top_n": 20,
        # 🔴 候选池宽度（2026-10-31 三轮，小资金约束下新增）：
        #    先按 20 日成交额取 pool_n 只候选，再按 |score|（趋势强度）取前 top_n 只持仓。
        #    pool_n == top_n ⇒ 等价于原行为（逐位不变）；pool_n > top_n ⇒ "宽进严选"。
        #    🔴 0 = **跟随 top_n**（缺省）—— 别写死 20，否则 top_n=10 时会静默变成"宽进严选"
        #    （2026-10-31 踩过：写死 20 让 top10 从 0.816 掉到 0.15，误判为"10 只不可救"）。
        "pool_n": 0,
        # 权重口径（2026-10-31 三轮新增，缺省 = 原行为）：
        #   score      —— |score_i| / Σ|score_j|（动量投票强度加权，原口径）
        #   risk_parity—— (|score_i|/σ_i) / Σ(|score_j|/σ_j)（再除标的一年化波动 ⇒ 每只风险贡献相近）
        "weight_mode": "score",
        # 方向模式（2026-10-31 三轮）：False = 多空对称（原行为）；True = 只做多（score<0 的腿清零）。
        #   交易分析：多头腿贡献 70% 净利、空头腿 30%，但空头腿在 10 只集中度下会放大回撤。
        "long_only": False,
        # 趋势强度门槛（2026-10-31 三轮）：|score| < 该值不持仓（缺省 0 = 原行为）。
        #   score = 多窗口符号投票均值，∈[-1,1]；0.6 表示"至少 3/5 个窗口同向"。
        "min_abs_score": 0.0,
        # ===== 震荡市闸门（2026-10-31 四轮；缺省关）=====
        # 依据：本机实测 BTC 效率系数 ER 分档下，趋势腿在低 ER（<0.10，震荡）为 -11.9bp/日、夏普 -2.05；
        # 中 ER +3.7bp/0.54；高 ER +24.8bp/3.53。⇒ 震荡市开趋势腿是自残。
        # ER = |close_t - close_{t-N}| / Σ|Δclose|（N 根日线，只用当日及以前）。
        # ===== 逻辑层开关（2026-10-31 五轮；缺省全是原行为）=====
        # ① 信号形态：sign=纯符号投票（原版）；ir=风险调整动量（m/σ，让高波动标的的"同向"打折）
        "mom_mode": "sign",
        # ③ 信号平滑（滞回）：score 用过去 k 日的**均值**代替当日值 ⇒ 抑制频繁翻向。
        #    依据：交易分析显示 62% 的仓位持有 ≤7 天且合计净亏 -78,749（噪音交易）。
        #    1 = 不平滑（原行为）。
        "score_smooth": 1,
        # ② 回撤风控（逐标的、连续减仓，不引入状态机）：
        #    多头按 20 日高点回撤、空头按 20 日低点反弹，超过 dd_soft 减半、超过 dd_hard 清零。
        #    0 = 关闭（原行为）。
        "dd_soft": 0.0,
        "dd_hard": 0.0,
        "dd_win": 20,
        "regime_gate": 0,     # 1=启用：ER < er_lo 时**不开新仓**（已有仓位仍按信号持有）
        "er_n": 20,           # ER 回看根数（日线）
        "er_lo": 0.10,        # 低于此值视为震荡市
        "min_age_bars": 90,
        # 信号：多窗口时间序列动量投票（逗号分隔）
        "windows": "15,20,25,30,35",
        # 波动率目标
        # 🔴 2026-10-31 老板定口径：**默认把分配的资金打满（保证金 100%）**，只有高风险策略才主动拉低。
        #    本策略 lev=1 ⇒ 保证金 = 名义 ⇒ 目标 total weight = 1.0。
        #    实现：scale = vol_target / 组合已实现波动；当 vol_target > 实际波动时 gross>1，
        #    weight = wg/max(gross,1) 归一化到 1 ⇒ **满仓**；波动高于 vol_target 时才按比例降。
        #    0.12 会让敞口只有 26%（币的年化波动约 45%）—— 2026-10-31 实测：
        #      vt 0.12 → 敞口 26.4% / 年化 22.1% / MDD 26.0%
        #      vt 0.60 → 敞口 98.7% / 年化 65.9% / MDD 50.1%（夏普反而 0.991→1.206）
        #    旧读数复现：--params '{"vol_target": 0.12}'
        "vol_target": 0.60,
        "vol_win": 30,
        "vol_cap": 3.0,
        # 市场闸门：BTC 在其 MA(gate_ma) 之下时，做多 score 乘 gate_cut（空头不动）
        # 实测（NOTES §12）：夏普 0.800→1.032（基准窗口）、全期 1.059→1.086；gate_cut=1.0 等于关闭
        # 实测（NOTES §14）：MA100 在**三个窗口一致优于** MA200 ——
        #   全期夏普 1.131 vs 1.077（MDD −28.3% vs −35.7%）；
        #   2023-11 起 1.101 vs 0.912；2025-01 起 1.021 vs 0.994 ⇒ 默认取 MA100。
        "gate_ma": 100,
        # 市场闸门作用在**仓位**（frac）而非方向：引擎的 signal 是目标方向、不做横截面归一化，
        # 把多头 score 清零 ⇒ 空头变满仓单边做空（实测 +74.7pct 掉到 +23.9pct）。
        # 🔴 历史：DEF-20261016-07 修好（frac 在 merge 环节不再被丢）之前，0.5 在引擎里
        #    **读数逐位不变**（那时只有信号型能表达，故缺省曾取 0.0）；修好后 frac 生效，
        #    2026-10-16 起缺省回到 **0.5**（研究层 0.5 优于 0.0）。
        "gate_cut": 0.5,
        # ===== 仓位口径（2026-10-23 引擎改口径后的正本）=====
        #   weight（缺省）—— 目标权重协议：weight = 设计权重归一化到 1x 权益，恒 ≤1；
        #                    敞口就是这个 weight（`notional_lev` 已于 2026-11-02 移除 ——
        #                    它从来不是杠杆，只是 weight 的乘数；本策略恒 1.0 ⇒ 删键零变化），
        #                    日频再平衡由 `weight_rebalance` 开（目标下移 = 减仓）。
        #   frac（旧口径）—— 保证金占可用现金比例 + runsum 分母补丁，**仅供历史 run 逐位复现**。
        "sizing_mode": "weight",
        # 真实敞口倍数：目标名义 = 权益 × weight。
        # （原式 = 权益 × weight × notional_lev，本策略 notional_lev 恒 1.0 ⇒ 同一表达式。
        #  2026-11-05 修契约漂移：该键已随引擎移除、策略层现 fail-closed，故删键。）
        # 要提敞口只能抬 weight（G 可到 vol_cap=3），**不许用杠杆换收益**（老板口径）；
        # 交易所杠杆 `lev` 只决定保证金占用与强平距离，与敞口正交。
        # 日频再平衡（契约 v7 的双向 weight）：开着 ⇒ 每根 bar 都按目标补/减；
        # 关着 ⇒ 只有信号边沿建仓，目标下移会**拒单**（"目标已满足"）。
        "weight_rebalance": True,
        # 🔴 目标组合重设（账本口径，DEF-20261023-03 主体）：引擎 2026-10-27 已实现、
        #    pipeline 已接线（三档优先级 pl > CONFIG 顶层 > CONFIG.params）。
        #    与 weight_rebalance 是**两件事**：前者是"目标"口径（目标下移就减，但只在策略给决策的
        #    那几根 bar 发生），本键是"账本"口径（每根 bar 把账本调向目标组合，同一成交时刻
        #    一批决策先净减后净增、reduce_only 在空仓上=无操作）。
        #    缺省 False ⇒ 与历史 run 逐位相同。横截面日频调仓类策略**必须打开**：
        #    不打开时实测下单兑现率 0.121 ⇒ 引擎报 status=unusable（读数不可用）。
        "target_portfolio": True,   # 2026-10-31 定稿：不开则兑现率 0.121/status=unusable
        # 再平衡死区（占权益）：|目标−现有|/权益 ≤ tol ⇒ 不动手（对手是权益漂移，不是目标变化）
        # 2026-10-31 二轮：0.01→0.10（交易分析：持有≤7天的仓位净亏 −78,749 = 噪音；
        #   死区放大后 increase 次数 5198→2970，夏普 1.2443→1.380、alpha +35.6%→+40.9%）
        "rebalance_tol": 0.10,
        # 每笔杠杆（保证金效率，与敞口正交；=1 时保证金 = 名义）。⚠️ >1 会拉近强平线。
        "lev": 1.0,
        # 仓位口径：逐笔 frac 的**分母**怎么写（**仅 sizing_mode="frac" 的旧口径用**）
        #   runsum   —— 抵消逐笔现金衰减 ⇒ Σfrac = Σ|w|（= 设计目标敞口），2026-10-16 缺省
        #   one      —— 不打折也不放大（对照；实测敞口只有设计的 ~1/3）
        #   amplified—— 历史口径 1/(1-前日已投敞口)，保留供对拍
        #   flat     —— 丢掉 frac 交给全局 size_fraction（对照）
        "frac_mode": "runsum",
        # 引擎原生仓位口径（frac_mode=flat 或 frac/weight 都未透传时生效）：
        "size_fraction": 0.05,   # 每笔保证金 = 可用现金 x 该值
        "max_positions": 50,     # 槽位上限
        "bars_warmup_bars": 260,
        "exclude_symbols": ["JUPUSDT"],
    },
}

REQUIRES = {
    "fields": [],
    "warmup_bars": 210,   # MA200 闸门需要 200 根预热
}


def _signal_sql(p):
    """返回信号 SQL：`ts_code, time, signal, weight, leverage`（新口径）
    或 `ts_code, time, signal, frac`（旧口径，`sizing_mode="frac"`，逐位复现历史 run）。

    时序（全部**只用当日及以前**）：
      · m<L>   = close/lag(close,L) - 1          —— 向后窗口
      · amt20  = 20 日均成交额（ROWS 19 PRECEDING..CURRENT）
      · liq_rk = 当日 amt20 降序名次 ⇒ 前 top_n 入池
      · port   = 池内 (score x 当日收益) 的均值（= 等权未缩放组合收益）
      · scale  = min(vt / (stddev(port) over 前 vol_win 日 x sqrt(365)), cap)
                 —— ROWS BETWEEN vol_win PRECEDING AND 1 PRECEDING **不含当日** ⇒ 无前视
      · W_i    = score_i / sum|score_j| x scale  （总名义 = scale x 100%）
      · gf     = 市场闸门（BTC 在 MA 之下时**多头**乘 gate_cut）

    ## 仓位口径（2026-10-23 引擎改口径后的正本 = `sizing_mode="weight"`）

    引擎的 `weight` = **目标名义 / 权益**（绝对口径，不是增量），且
    `目标名义 = 权益 × weight`；`weight ∈ [0,1]` 是契约 v7 的硬边界。
    （2026-11-02 起 `notional_lev` 已移除 —— 原式 `权益 × weight × notional_lev` 的乘数恒 1.0，
     删键即化简为上式，逐位恒等；要放大名义请抬 `weight` 或走 `frac` + `leverage`。）
    于是本策略这样表达（**杠杆与仓位彻底解耦**）：

        Wg_i     = |score_i|/Σ|score_j| × scale × gf_i      （设计权重，含闸门）
        G        = Σ_i Wg_i                                  （当日设计总敞口，≤ vol_cap）
        weight_i = Wg_i / max(G, 1)                          （**归一化到 1x 权益**，恒 ≤ 1）
        真实敞口 = min(G, 1)

    ⇒ `weight` 口径与旧口径的**实际风险同档**（旧口径 frac 是保证金占可用现金，
    1x 杠杆下总名义被现金卡在 1× 权益内），但**不再有"逐笔现金衰减"**：旧口径要在
    SQL 里写 `runsum` 分母去抵消它（历史补丁），现在引擎按"权益×weight − 已有市值"
    补买/减仓，天然没有顺序偏斜、也不产生"资金不足"拒单。
    ⇒ 要"按设计满仓"（G 可到 vol_cap=3）现在只能把 `weight` 写到 >1 —— 那是**提杠杆**，
    要单独决策、**缺省不开**；而 `weight ∈ [0,1]` 是硬边界 ⇒ 走不通就别硬塞。

    `weight_rebalance=True`（缺省开）⇒ 每根 bar 都出目标决策：目标下移走**减仓**
    （`rebalance_tol` = 死区，占权益），这正是"日频调仓"在旧口径里表达不出来的那半。
    """
    wins = [int(x) for x in str(p["windows"]).split(",") if x.strip()]
    mom_cols = ",\n".join(
        "           close / lag(close, %d) OVER w - 1.0 AS m%d" % (w, w) for w in wins)
    sgn_sum = " + ".join("sign(m%d)" % w for w in wins)
    n = len(wins)
    sizing_mode = str(p.get("sizing_mode", "weight"))
    if sizing_mode not in ("weight", "frac"):
        raise ValueError(f"sizing_mode 只能是 weight / frac，得到 {sizing_mode!r}")
    mode = str(p.get("frac_mode", "one"))
    frac_col = "__unused" if mode == "flat" else "frac"
    # ⚠️ 不能在 SQL 里写 '%s' 再比字符串 —— 本模板用 printf 风格 %，SQL 里已有 `%% 30`
    #    （取模），两者混用会让 Python 把 `%s` 之后的 `v`(one 的 v) 当成格式码。
    #    故分母表达式**在 Python 侧拼好**再替换。
    if mode == "amplified":
        denom_expr = "greatest(1.0 - f.expo_prev, 0.20)"
    elif mode == "one":
        denom_expr = "1.0"
    else:                       # runsum / voltarget（缺省）：抵消逐笔现金衰减
        denom_expr = "greatest(1.0 - coalesce(f.w_before, 0.0), 0.05)"
    body = """
WITH b AS (
    SELECT ts_code, time, close, amount,
%s,
           avg(amount) OVER (PARTITION BY ts_code ORDER BY time
                             ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS amt20,
           count(*)    OVER (PARTITION BY ts_code ORDER BY time
                             ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS age_bars,
           close / lag(close, 1) OVER w - 1.0 AS r1
    FROM bars
    WINDOW w AS (PARTITION BY ts_code ORDER BY time)
), s AS (
    SELECT *, (%s) / %d.0 AS score
    FROM b
    WHERE m%d IS NOT NULL
), rk AS (
    SELECT *,
           CASE WHEN age_bars >= %d AND amt20 > 0
                THEN row_number() OVER (PARTITION BY time ORDER BY amt20 DESC, ts_code)
           END AS liq_rk,
           -- 池**每 30 天重排一次**（相位与研究层同源：距 2019-09-08 的天数 %% 30 == 0）。
           -- 实测：每日重排把换手推到 97/年、同区间收益由 +126 pct 掉到 +23 pct ——
           -- 池成员稳定性本身就是这条策略的一部分（见 NOTES §4）。
           datediff('day', DATE '2019-09-08', CAST(time AS DATE)) %% 30 AS reb_phase
    FROM s
), pk0 AS (
    -- 🔴 2026-10-16 修（开发模式；独立复审实测）：**重排日必须写 1/0 两个值**。
    --    原写法 `CASE ... THEN 1 ELSE NULL END` + `coalesce(last_value(...),0)` 只置 1、从不置 0
    --    ⇒ `in_pool` **单调累积**：标的掉出前 20 名后永久留池。实测只数从 1（2019-10）单调涨到
    --    **170（2026-10）**，而设计是"当时前 20 名" ⇒ 槽位被历史成员占满（拒单 1152 条
    --    「仓位已满」）、敞口只剩设计 0.37x、夏普被拖到 0.744（研究层同配置 1.040）。
    --    改法：重排日显式写 **1（选中）/ 0（未选中）**，非重排日 NULL ⇒ IGNORE NULLS 向前填充
    --    带的是"最近一次重排日的完整选择集合"，掉出者拿到 0。
    SELECT *, CASE WHEN reb_phase = 0
                   THEN CASE WHEN liq_rk <= %d THEN 1 ELSE 0 END
              END AS reb_pick
    FROM rk
), pk AS (
    -- 其余日子沿用最近一次重排日的选择（IGNORE NULLS 向前填充）
    SELECT *, coalesce(last_value(reb_pick IGNORE NULLS)
                       OVER (PARTITION BY ts_code ORDER BY time), 0) AS in_pool
    FROM pk0
), port AS (
    SELECT time, avg(CASE WHEN in_pool = 1 THEN score * r1 END) AS pr
    FROM pk GROUP BY time
), sc AS (
    SELECT time,
           coalesce(least(%s / nullif(
               stddev_samp(pr) OVER (ORDER BY time
                   ROWS BETWEEN %d PRECEDING AND 1 PRECEDING) * sqrt(365.0)
           , 0.0), %s), 1.0) AS scale
    FROM port
), btc AS (
    -- 市场闸门：BTC 在其 MA(gate_ma) 之上 = 允许做多；之下 = **多头仓位**乘 gate_cut。
    -- 🔴 作用在**仓位**（frac）而非**方向**（signal）：引擎的 signal 是目标方向、不做横截面归一化，
    --    把多头 score 清零 ⇒ 空头变**满仓单边做空**（研究层是空头约半仓）⇒ 实测 +74.7pct 掉到 +23.9pct。
    -- 缺 BTC 数据时 coalesce 到 TRUE（不施加闸门，保持原行为）。
    SELECT time,
           close > avg(close) OVER (ORDER BY time
                       ROWS BETWEEN %d PRECEDING AND CURRENT ROW) AS bull
    FROM bars WHERE ts_code = 'BTCUSDT'
), btc_ad AS (
    -- ER 的两层：先算 |Δclose|，再滚动求和；最后除以 N 根净位移（窗口函数不可嵌套）
    SELECT time, close, abs(close - lag(close) OVER (ORDER BY time)) AS ad
    FROM bars WHERE ts_code = 'BTCUSDT'
), btc_adn AS (
    SELECT time, close,
           sum(ad) OVER (ORDER BY time ROWS BETWEEN %d PRECEDING AND CURRENT ROW) AS ad_n
    FROM btc_ad
), btc_er AS (
    SELECT time,
           abs(close - lag(close, %d) OVER (ORDER BY time)) / nullif(ad_n, 0) AS er
    FROM btc_adn
), w AS (
    SELECT p.ts_code, p.time, p.score, p.in_pool, c.scale,
           (CASE WHEN p.score > 0 AND coalesce(bt.bull, TRUE) = FALSE THEN %s ELSE 1.0 END) AS gf,
           -- 🔴 分母用**未缩放**的 |score| 求和 ⇒ 闸门降的是**总敞口**，不是把剩下的腿重新归一化。
           --    2026-10-16 实测：若分母也乘 gate_cut，多头清零时空头会被放大到满仓（相当于加倍做空），
           --    把引擎读数从 +74.7pct（无闸门）打到 +24.8pct —— 与研究层「降总敞口」的口径相反。
           sum(abs(p.score)) FILTER (WHERE p.in_pool = 1) OVER (PARTITION BY p.time) AS denom
    FROM pk p JOIN sc c USING (time) LEFT JOIN btc bt USING (time)
), tgt AS (
    SELECT ts_code, time, score, in_pool, gf,
           CASE WHEN in_pool = 1 AND score <> 0 AND denom > 0
                THEN abs(score) / denom * scale ELSE 0.0 END AS w
    FROM w
), dly AS (
    SELECT time, sum(w * gf) AS gross FROM tgt GROUP BY time
), pe AS (
    SELECT time, coalesce(lag(gross) OVER (ORDER BY time), 0.0) AS expo_prev FROM dly
), f AS (
    -- ===== 仓位口径的分叉点（2026-10-23）=====
    --   `w`     = 设计权重（未乘闸门、未归一化）
    --   `wg`    = 闸门后的设计权重 = w × gf
    --   `gross` = 当日设计总敞口 Σwg（缺省口径下 ≤ vol_cap）
    --   `w_before` = **只给旧 frac 口径**用的同一次决策内运行和（见下）
    --
    -- 🔴 旧口径（`sizing_mode="frac"`，2026-10-16 ~ 10-22）为什么要 `w_before`：
    --    当时引擎按 ts_code 顺序**逐笔**从"可用现金"扣保证金，第 i 笔的 cash =
    --    权益 x (1 - Σ_{j<i}|frac_j|)，所以"目标名义 = w x 权益"要求
    --    frac_i = w_i / (1 - Σ_{j<i}|w_j|)。那是**绕引擎增量口径的补丁**：
    --    能对上 Σfrac = Σ|w|，但换手/顺序仍会咬人（NOTES §20）。
    --    新口径 `weight` 是**绝对口径**（目标名义/权益），引擎按"权益×weight − 已有市值"
    --    补买/减仓 ⇒ 不需要、也不该再用它（用了反而是重复放大）。
    --    保留它的唯一理由：让历史 run 能用 `sizing_mode="frac"` 逐位复现。
    SELECT ts_code, time, w, gf, in_pool, score, expo_prev,
           w * gf AS wg,
           sum(w * gf) OVER (PARTITION BY time) AS gross,
           sum(w * gf) OVER (PARTITION BY time ORDER BY ts_code
                             ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS w_before
    FROM tgt JOIN pe USING (time)
)
"""
    body = body % (mom_cols, sgn_sum, n, wins[-1], int(p["min_age_bars"]),
                   int(p["top_n"]), float(p["vol_target"]), int(p["vol_win"]),
                   float(p["vol_cap"]), int(p["gate_ma"]) - 1,
                   int(p["er_n"]) - 1, int(p["er_n"]), float(p["gate_cut"]))

    # ===== 2026-10-31 三轮：宽进严选 + 风险平价权重（两个都**缺省关**，关时 SQL 与逐位行为不变）=====
    # 起因：老板「总仓位 10 只不能变（小资金）」。10 只 vs 20 只实测夏普 0.816 vs 1.2443
    # （MDD 27.93% vs 16.71%）—— 集中度上升后必须换两个东西来补：
    #   ① 选池：原来"流动性前 10 就持仓"，集中度=流动性顺位；改成"流动性前 pool_n 里按 |score| 选前 top_n"
    #      ⇒ 池宽（分散度）与持仓数（资金占用）解耦；
    #   ② 权重：等 score 权重会让高波动币主导组合风险；risk_parity 再除 σ ⇒ 每只贡献相近风险。
    pool_n = int(p.get("pool_n") or p["top_n"])   # 0/None ⇒ 跟随 top_n（原行为）
    weight_mode = str(p.get("weight_mode", "score"))
    if weight_mode not in ("score", "risk_parity"):
        raise ValueError(f"weight_mode 只能是 score / risk_parity，得到 {weight_mode!r}")
    if pool_n < int(p["top_n"]):
        raise ValueError(f"pool_n({pool_n}) 不能小于 top_n({p['top_n']})")
    if weight_mode == "risk_parity":
        # 标的一年化波动（只用过去 vol_win 根，不含当日）—— 窗口函数不能嵌套，故单开一层 b2
        body = body.replace(
            "), s AS (",
            "), b2 AS (SELECT *, stddev_samp(r1) OVER (PARTITION BY ts_code ORDER BY time "
            "ROWS BETWEEN %d PRECEDING AND CURRENT ROW) AS sig FROM b), s AS (" % int(p["vol_win"]))
        body = body.replace("    FROM b\n    WHERE m%d IS NOT NULL" % wins[-1],
                            "    FROM b2\n    WHERE m%d IS NOT NULL" % wins[-1])
        body = body.replace("SELECT p.ts_code, p.time, p.score, p.in_pool, c.scale,",
                            "SELECT p.ts_code, p.time, p.score, p.sig, p.in_pool, c.scale,")
        body = body.replace("sum(abs(p.score)) FILTER (WHERE p.in_pool = 1)",
                            "sum(abs(p.score) / greatest(p.sig, 0.0001)) FILTER (WHERE p.in_pool = 1)")
        body = body.replace("THEN abs(score) / denom * scale ELSE 0.0 END AS w",
                            "THEN (abs(score) / greatest(sig, 0.0001)) / denom * scale ELSE 0.0 END AS w")
    _smooth = int(p.get("score_smooth", 1) or 1)
    if _smooth > 1:
        _old_s = (("), s AS (\n"
                   "    SELECT *, (%s) / %d.0 AS score\n"
                   "    FROM b\n"
                   "    WHERE m%d IS NOT NULL") % (sgn_sum, n, wins[-1]))
        _new_s = (("), s0 AS (\n"
                   "    SELECT *, (%s) / %d.0 AS score_raw\n"
                   "    FROM b\n"
                   "    WHERE m%d IS NOT NULL\n"
                   "), s AS (\n"
                   "    SELECT *, avg(score_raw) OVER (PARTITION BY ts_code ORDER BY time\n"
                   "                  ROWS BETWEEN " + str(_smooth - 1) + " PRECEDING AND CURRENT ROW) AS score\n"
                   "    FROM s0") % (sgn_sum, n, wins[-1]))
        body = body.replace(_old_s, _new_s, 1)
    mom_mode = str(p.get("mom_mode", "sign"))
    if mom_mode not in ("sign", "ir"):
        raise ValueError(f"mom_mode 只能是 sign / ir，得到 {mom_mode!r}")
    if mom_mode == "ir":
        # 风险调整动量：score = Σ(m_i / σ_i) / n，σ_i 用"变异系数"近似日波动率
        #   = stddev(close, 20) / avg(close)，避免再套一层窗口（DuckDB 窗口函数不可嵌套）
        body = body.replace(
            "           avg(amount) OVER (PARTITION BY ts_code ORDER BY time\n"
            "                             ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS amt20,",
            "           avg(amount) OVER (PARTITION BY ts_code ORDER BY time\n"
            "                             ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS amt20,\n"
            "           stddev_samp(close) OVER (PARTITION BY ts_code ORDER BY time\n"
            "                             ROWS BETWEEN {dwm1} PRECEDING AND CURRENT ROW)\n"
            "             / nullif(avg(close) OVER (PARTITION BY ts_code ORDER BY time\n"
            "                             ROWS BETWEEN {dwm1} PRECEDING AND CURRENT ROW), 0) AS sigm,".format(
                dwm1=int(p.get("mom_sig_win", 20)) - 1))
        body = body.replace(
            "    SELECT *, (%s) / %d.0 AS score" % (sgn_sum, n),
            "    SELECT *, (%s) / %d.0 AS score" % (
                " + ".join("sign(m%d) * least(abs(m%d) / nullif(sigm, 0.0001), 3.0)" % (x, x) for x in wins), n))
    if float(p.get("dd_soft", 0) or 0) > 0:
        body = body.replace(
            "           close / lag(close, 1) OVER w - 1.0 AS r1",
            "           close / lag(close, 1) OVER w - 1.0 AS r1,\n"
            "           close / nullif(max(close) OVER (PARTITION BY ts_code ORDER BY time\n"
            "                             ROWS BETWEEN {dwm1} PRECEDING AND CURRENT ROW), 0) - 1.0 AS dd_hi,\n"
            "           close / nullif(min(close) OVER (PARTITION BY ts_code ORDER BY time\n"
            "                             ROWS BETWEEN {dwm1} PRECEDING AND CURRENT ROW), 0) - 1.0 AS dd_lo".format(
                dwm1=int(p.get("dd_win", 20)) - 1))
        _gc = float(p["gate_cut"])
        body = body.replace(
            "THEN %s ELSE 1.0 END) AS gf," % _gc,
            "THEN %s ELSE 1.0 END) AS gf,\n"
            "           (CASE WHEN p.score > 0 AND p.dd_hi <= -{dh} THEN 0.0\n"
            "                 WHEN p.score > 0 AND p.dd_hi <= -{ds} THEN 0.5\n"
            "                 WHEN p.score < 0 AND p.dd_lo >= {dh} THEN 0.0\n"
            "                 WHEN p.score < 0 AND p.dd_lo >= {ds} THEN 0.5 ELSE 1.0 END) AS rf,".format(
                ds=float(p["dd_soft"]),
                dh=float(p.get("dd_hard") or p["dd_soft"])) % _gc)
        body = body.replace("THEN abs(score) / denom * scale ELSE 0.0 END AS w",
                            "THEN abs(score) / denom * scale * rf ELSE 0.0 END AS w")
    if int(p.get("regime_gate", 0)) == 1:
        # 震荡市闸门：ER < er_lo 时把**设计权重**乘 0（不开新仓；已有仓位由 target 协议自然衰减到 0）
        body = body.replace(
            "FROM pk p JOIN sc c USING (time) LEFT JOIN btc bt USING (time)",
            "FROM pk p JOIN sc c USING (time) LEFT JOIN btc bt USING (time) LEFT JOIN btc_er e USING (time)")
        body = body.replace(
            "       sum(abs(p.score)) FILTER (WHERE p.in_pool = 1) OVER (PARTITION BY p.time) AS denom",
            "       (CASE WHEN e.er IS NOT NULL AND e.er < %r THEN 0.0 ELSE 1.0 END) AS rg,\n"
            "       sum(abs(p.score)) FILTER (WHERE p.in_pool = 1) OVER (PARTITION BY p.time) AS denom"
            % float(p["er_lo"]))
        body = body.replace("THEN abs(score) / denom * scale ELSE 0.0 END AS w",
                            "THEN abs(score) / denom * scale * rg ELSE 0.0 END AS w")
    long_only = bool(p.get("long_only", False))
    min_abs = float(p.get("min_abs_score", 0.0) or 0.0)
    if long_only or min_abs > 0.0:
        # 过滤腿（缺省关；关时 SQL 与逐位行为不变）—— 分母与分子**同一条件**，
        # 否则被过滤的腿仍占名额会把剩下的腿缩水（= 变相降杠杆，不是"只做多"）。
        cond_p = "p.in_pool = 1"
        cond_t = "in_pool = 1"
        if min_abs > 0.0:
            cond_p += " AND abs(p.score) >= %r" % min_abs
            cond_t += " AND abs(score) >= %r" % min_abs
        if long_only:
            cond_p += " AND p.score > 0"
            cond_t += " AND score > 0"
        body = body.replace("FILTER (WHERE p.in_pool = 1)", "FILTER (WHERE %s)" % cond_p)
        body = body.replace("CASE WHEN in_pool = 1 AND score <> 0 AND denom > 0",
                            "CASE WHEN %s AND score <> 0 AND denom > 0" % cond_t)
    if pool_n > int(p["top_n"]):
        body = body.replace(
            "), pk0 AS (",
            "), rk2 AS (\n    SELECT *, CASE WHEN liq_rk <= %d THEN row_number() OVER "
            "(PARTITION BY time ORDER BY abs(score) DESC, ts_code) END AS sc_rk\n    FROM rk\n), pk0 AS (" % pool_n, 1)
        body = body.replace("THEN CASE WHEN liq_rk <= %d THEN 1 ELSE 0 END" % int(p["top_n"]),
                            "THEN CASE WHEN sc_rk <= %d THEN 1 ELSE 0 END" % int(p["top_n"]))
        body = body.replace("    FROM rk\n), pk AS (", "    FROM rk2\n), pk AS (")
    if sizing_mode == "weight":
        # 🔴 新口径（2026-10-23，引擎契约 v7 + `--weight-rebalance`）：
        #    `weight = wg / max(gross, 1)` ⇒ Σweight = min(gross, 1) ≤ 1（**恒满足 weight∈[0,1]**，
        #    因此永远不会因"weight 越界"被拒单），"几倍名义"= `weight` 本身
        #    （`notional_lev` 已于 2026-11-02 移除，别再写它；要放大名义就抬 weight 或 frac+leverage）。
        #    `leverage` 列 = 每笔杠杆（保证金效率，与敞口正交）：=1 时保证金 = 名义。
        tail = """
SELECT f.ts_code, f.time,
       CAST(CASE WHEN f.in_pool = 1 AND f.score <> 0 THEN sign(f.score) ELSE 0 END AS INTEGER) AS signal,
       CASE WHEN f.in_pool = 1 AND f.score <> 0
            THEN f.wg / greatest(f.gross, 1.0)
            ELSE 0.0 END AS weight,
       %s AS leverage
FROM f
ORDER BY f.ts_code, f.time
""" % (float(p.get("lev", 1.0)),)
    else:
        tail = """
SELECT f.ts_code, f.time,
       CAST(CASE WHEN f.in_pool = 1 AND f.score <> 0 THEN sign(f.score) ELSE 0 END AS INTEGER) AS signal,
       CASE WHEN f.in_pool = 1 AND f.score <> 0 THEN
            least(f.w * f.gf / (%s) / %s, 1.0)
            ELSE 0.0 END AS %s
FROM f
ORDER BY f.ts_code, f.time
""" % (denom_expr, float(p.get("lev", 1.0)), frac_col)
    return body + tail


def signals(ctx):
    """目标方向 + 目标权重（缺省）或逐笔保证金比例（`sizing_mode="frac"`，旧口径）。"""
    return ctx.sql_signal(_signal_sql(CONFIG["params"]))


def manage(ctx):
    """无止损、无止盈、无时间止损 —— 出场只由信号翻转驱动。"""
    return None
