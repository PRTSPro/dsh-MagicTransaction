# -*- coding: utf-8 -*-
r"""加密超跌反弹（B2 迁移版，2026-10-03）—— **保留核心思想、按加密口径大改**。

正本说明与实测结论：`工作区\加密B2_20261003\`（评估报告 + 回测产物）。
A 股原型：`b2_lowvol.py`（= `b2_managed.py` 换低波动池），原版 `基础B2战法.py`。

## 一、保留的核心思想（三条，缺一条就不是 B2）

1. **只在低波动标的里做超跌反弹** —— 研究结论：B2 的失血点是高波动票
   （A 股全市场 415 笔硬止损均值 −11.4%；60 日波动 <3% 的票信号期望 +1.86%、
   >4% 的票 −0.87%）。加密版把"低波动池"从**池库**搬进**信号 SQL 的每日横截面**。
2. **不接飞刀：超跌 + 当日反转确认才买** —— 超跌（近 N 日跌幅达阈值）**且**当日
   阳线 + 涨幅达阈值 + 收盘在当日区间上部（拒绝长上影）**且**不远离均线。
3. **博反弹、快止损、不恋战** —— 硬止损 + ATR 追踪止损 + 到期无条件出场。

## 二、按加密口径大改的地方（逐条对照 A 股原型）

| 维度 | A 股 `b2_lowvol.py` | 本文件（加密） | 为什么必须改 |
|:--|:--|:--|:--|
| 宇宙 | `pool:b2_lowvol_800`（中证800真时点 ∩ 月末 vol60<3%） | 信号 SQL 内**每日横截面**筛选：`vol60 ∈ [lo, hi]` ∩ `adv30 ≥ 门槛` | 加密**没有池库**（`pool:` 属 A 股域，两域不混跑）；且加密 528 只标的的池无法预先物化 |
| 波动率门槛 | 绝对值 <3% | **区间** [1.5%, 6.0%] | 加密 vol60 中位数 ≈4.74%、p05≈2.94% —— 照抄 3% 只剩 34/522 只；**下界是为剔除锚定资产**（USDC 0.02% / XAUT 1.34% / PAXG 1.35% / BTCDOM 1.02%），它们的"超跌反弹"没有经济含义 |
| 超卖指标 | KDJ(9,3,3) 的 J 值（取自 `ducklake_ind`） | **近 N 日跌幅** + 均线偏离 | ① 加密**没有指标库**（`fin_sql`/`ind` 是 A 股 lake 分支专属，加密域静默忽略）；② KDJ 是 EMA 递归，SQL 窗口函数算不了；③ 跌幅/偏离是同一语义的无递归表达 |
| 反转确认 | 阳线 + 涨幅 ≥4% + 上影/实体 ≤0.03 | 阳线 + 涨幅 ≥5%（可调）+ `(high−close)/(high−low) ≤ 0.35` | 加密日波动是 A 股 2~3 倍，"上影/实体"在长实体日会被放大；改用**收盘在区间上部**这一更稳的等价语义 |
| 流动性与"僵尸币" | 成交额 ≥5e7 元 | `adv30 ≥ 2e7 USDT` | 加密低波动端混着锚定币与低流动性小币，两道门槛缺一不可 |
| 部分止盈 | 12% 卖半 → 保本抬损 | ❌ **删除** | 加密 `ctx.close()` **恒全平**（引擎 `pf.close` 不接受部分量）—— 框架层不支持，不是选择 |
| 跌停重试窗 | 触发后 15 日逐日重试 | ✅ **保留**（`exit_retry_bars`）+ 之后每 10 根兜底直到区间末 | 理由**不只是**跌停：重试窗同时承担**两遍管线的时序容错** —— manage 读冻结锚点态，而终跑入场受 `max_positions` 限制、可能晚很多（实测 BEAMX 晚 25 天、STX 晚 6 个月）。删掉它 ⇒ 出场单落在"尚未持有"的日期 → `reduce_only` 拒单 → 剪枝删除 → **仓位永不平**（实测持有 696 天、−86%） |
| 持仓期不加仓 | `ctx.block_entries(...)` | ⚠️ 降级为**信号保持窗**（`cool_bars`） | 加密 `block_entries` **未实现**（`managed_crypto` 的 `blocks` 恒空）；保持窗 = 一次入场只出一个 `0→1` 边沿。**残留**：保持窗过后若仓位仍在（未止损/未到期），仍会加仓（实测 86 笔开仓中有 **13 笔 increase**）|
| 风控 DD | 250 日滚动回撤 >25% 清仓 + 暂停开仓 | 120 日滚动回撤 >25% **清仓**；暂停开仓 ❌ 无载体 → 用 **BTC regime** 代理 | 加密节奏快，250 日太长；`paused` 需要拦 signals 的买单，加密无此机制（`block_entries` 未实现） |
| regime 过滤 | `regime_filter_strong` 原版关闭、未实现 | **BTC > MA50 才开新仓**（可关） | 系统性下跌里超跌反弹会连续止损；用 BTC 做市场 regime 是加密域的等价物 |
| 年化 / 日历 | 244 天、Asia/Shanghai | **365 天、UTC 7×24** | 加密口径 |
| 资金费 | 无 | **固定 0.0001/8h**（可换真实费率表 / 关） | 永续持仓要付资金费；持仓 15 天 ≈ 0.45% 名义额（1x 时同权益比） |
| 方向 | 只做多 | **只做多**（本版） | ⚠️ 加密**可以**做空，但**框架不支持信号驱动开空**：signals 值域恒 {0,1}，且 manage 的 `ctx.bars()` 只含持仓标的 ⇒ 双向翻转需要框架扩展（见报告"待决"节） |

## 三、⚠️ 已知边界（用之前先读）

1. **预热与下单窗口未分离**：A 股用 `CONFIG["bars_start"]` 把装配起点与下单窗口分开；
   加密装配**不支持 `bars_start`** ⇒ 本文件用 `period` 起点提前 + 信号 SQL 里
   `time >= trade_start` 硬门槛达到同一效果（预热期只算指标、不出信号）。
2. **标的清单是静态内联的 523 只**（`crypto_symbols`，取自 `ducklake_crypto.kline` 全部
   `freq='1d'` 标的，剔除 5 个含中文名的符号——`universe` 语法只允许 `[A-Z0-9]`）。
   新上市合约需手工补入；这**不是**前视（新币上市前本就无数据，窗口条件会自动挡住），
   但库里只有**当前在役**合约 ⇒ **存在幸存偏差**（回测期内的退市合约不在库中）。
3. **`frac` 语义 = 保证金比例**（引擎口径），1x 时与 A 股"投入现金比例"等价。
4. **满仓 `frac=1.0` 恒被拒**（引擎已知边界）⇒ 本文件用 0.30/仓 × 3 仓 = 90% 上限。
5. **出场锚点与权益分离**（框架层，2026-10-03 修）：`run_manage_crypto` 的持仓锚点恒取
   **首轮幻想试跑**（`state_dir`），权益取**当前轮真实试跑**（`equity_state_dir`）—— 与 A 股
   `run_manage(anchors_dir=state_dir)` 同构。两者混用会让第 2 轮起的 manage 看不到"已被
   上一轮平掉"的标的的出场需求 ⇒ 孤儿仓位永不平仓。
6. **信号保持窗的残留加仓**：保持窗只挡 `cool_bars` 根内的重复入场；若仓位因跳空/止损
   延迟仍在账上，之后的新信号会**加仓**（A 股靠 `block_entries` 挡，加密无载体）。
6. **资金费口径**：缺省 `--funding-rate 0.0001`（假设 8h 周期）；真实费率表目前只覆盖
   21 只主流（`ducklake_crypto.funding`），**池内多数标的不在其中** ⇒ 真实费率路径对本策略
   基本不可用，除非补拉资金费历史。三种口径的年化含义不同，比较前先看 `crypto.funding_mode`。
"""

CONFIG = {
    "name": "crypto_b2_reversal",
    "freq": "day",                       # 必须与 bars="crypto:1d" 一致（pipeline 会校验）
    "bars": "crypto:1d",
    "universe": ["crypto:BTCUSDT"],      # 必填项；实际标的走 crypto_symbols（见 sources 优先级）
    # 全池：ducklake_crypto.kline 里 freq='1d' 的全部标的（523 只；2026-10-03 快照）
    "crypto_symbols": [
        "0GUSDT", "1000000BOBUSDT", "1000000MOGUSDT", "1000BONKUSDT", "1000CATUSDT", "1000CHEEMSUSDT", "1000FLOKIUSDT", "1000LUNCUSDT",
        "1000PEPEUSDT", "1000RATSUSDT", "1000SATSUSDT", "1000SHIBUSDT", "1000XECUSDT", "1INCHUSDT", "1MBABYDOGEUSDT", "2ZUSDT",
        "4USDT", "AAVEUSDT", "ACEUSDT", "ACHUSDT", "ACTUSDT", "ACUUSDT", "ADAUSDT", "AEROUSDT",
        "AEVOUSDT", "AGLDUSDT", "AGTUSDT", "AIAUSDT", "AIGENSYNUSDT", "AINUSDT", "AIOTUSDT", "AIOUSDT",
        "AIXBTUSDT", "AKEUSDT", "AKTUSDT", "ALCHUSDT", "ALGOUSDT", "ALICEUSDT", "ALLOUSDT", "ALLUSDT",
        "ALPINEUSDT", "ALTUSDT", "ANIMEUSDT", "ANKRUSDT", "APEUSDT", "API3USDT", "APRUSDT", "APTUSDT",
        "ARBUSDT", "ARCUSDT", "ARIAUSDT", "ARKMUSDT", "ARKUSDT", "ARPAUSDT", "ARUSDT", "ARXUSDT",
        "ASRUSDT", "ASTERUSDT", "ASTRUSDT", "ATHUSDT", "ATOMUSDT", "ATUSDT", "AUCTIONUSDT", "AUSDT",
        "AVAAIUSDT", "AVAUSDT", "AVAXUSDT", "AVNTUSDT", "AWEUSDT", "AXLUSDT", "AXSUSDT", "AZTECUSDT",
        "B2USDT", "BABYUSDT", "BANANAS31USDT", "BANANAUSDT", "BANDUSDT", "BANKUSDT", "BANUSDT", "BARDUSDT",
        "BASEDUSDT", "BASUSDT", "BATUSDT", "BBUSDT", "BCHUSDT", "BEAMXUSDT", "BEATUSDT", "BELUSDT",
        "BERAUSDT", "BICOUSDT", "BIGTIMEUSDT", "BILLUSDT", "BIOUSDT", "BIRBUSDT", "BLESSUSDT", "BLUAIUSDT",
        "BLURUSDT", "BMTUSDT", "BNBUSDT", "BNTUSDT", "BOMEUSDT", "BRETTUSDT", "BREVUSDT", "BROCCOLI714USDT",
        "BROCCOLIF3BUSDT", "BRUSDT", "BSBUSDT", "BSVUSDT", "BTCDOMUSDT", "BTCUSDT", "BTRUSDT", "BTWUSDT",
        "BULLAUSDT", "BUSDT", "C98USDT", "CAKEUSDT", "CAPUSDT", "CARVUSDT", "CATIUSDT", "CCUSDT",
        "CELOUSDT", "CELRUSDT", "CETUSUSDT", "CFGUSDT", "CFXUSDT", "CGPTUSDT", "CHILLGUYUSDT", "CHIPUSDT",
        "CHRUSDT", "CHZUSDT", "CKBUSDT", "CLANKERUSDT", "CLOUSDT", "COAIUSDT", "COLLECTUSDT", "COMPUSDT",
        "COOKIEUSDT", "COTIUSDT", "COWUSDT", "CROSSUSDT", "CRVUSDT", "CTKUSDT", "CTRUSDT", "CTSIUSDT",
        "CTUSDT", "CUSDT", "CVCUSDT", "CVXUSDT", "CYBERUSDT", "CYSUSDT", "DASHUSDT", "DATAIPUSDT",
        "DEEPUSDT", "DEXEUSDT", "DIAUSDT", "DODOXUSDT", "DOGEUSDT", "DOGSUSDT", "DOLOUSDT", "DOODUSDT",
        "DOSUSDT", "DOTUSDT", "DRIFTUSDT", "DUSKUSDT", "DYDXUSDT", "DYMUSDT", "EDENUSDT", "EDGEUSDT",
        "EDUUSDT", "EGLDUSDT", "EIGENUSDT", "ELSAUSDT", "ENAUSDT", "ENJUSDT", "ENSOUSDT", "ENSUSDT",
        "EPICUSDT", "ERAUSDT", "ESPORTSUSDT", "ESPUSDT", "ETCUSDT", "ETHFIUSDT", "ETHUSDT", "ETHWUSDT",
        "EULUSDT", "EVAAUSDT", "FARTCOINUSDT", "FETUSDT", "FFUSDT", "FHEUSDT", "FIDAUSDT", "FIGHTUSDT",
        "FILUSDT", "FLOCKUSDT", "FLOWUSDT", "FLUIDUSDT", "FLUXUSDT", "FOGOUSDT", "FOLKSUSDT", "FORMUSDT",
        "FRAXUSDT", "FUSDT", "GALAUSDT", "GASUSDT", "GENIUSUSDT", "GIGGLEUSDT", "GLMUSDT", "GMTUSDT",
        "GMXUSDT", "GOATUSDT", "GPSUSDT", "GRAMUSDT", "GRASSUSDT", "GRIFFAINUSDT", "GRTUSDT", "GRVTUSDT",
        "GTCUSDT", "GUAUSDT", "GUNUSDT", "GUSDT", "GWEIUSDT", "HAEDALUSDT", "HANAUSDT", "HBARUSDT",
        "HEIUSDT", "HEMIUSDT", "HIVEUSDT", "HMSTRUSDT", "HOLOUSDT", "HOMEUSDT", "HOTUSDT", "HUMAUSDT",
        "HUSDT", "HYPERUSDT", "HYPEUSDT", "ICNTUSDT", "ICPUSDT", "IDOLUSDT", "IDUSDT", "ILVUSDT",
        "IMXUSDT", "INITUSDT", "INJUSDT", "INUSDT", "INXUSDT", "IOSTUSDT", "IOTAUSDT", "IOTXUSDT",
        "IOUSDT", "IRYSUSDT", "JASMYUSDT", "JCTUSDT", "JELLYJELLYUSDT", "JOEUSDT", "JSTUSDT", "JTOUSDT",
        "JUPUSDT", "KAIAUSDT", "KAITOUSDT", "KASUSDT", "KATUSDT", "KAVAUSDT", "KERNELUSDT", "KGENUSDT",
        "KITEUSDT", "KMNOUSDT", "KNCUSDT", "KOMAUSDT", "KSMUSDT", "LABUSDT", "LAUSDT", "LAYERUSDT",
        "LDOUSDT", "LIGHTUSDT", "LINEAUSDT", "LINKUSDT", "LISTAUSDT", "LITUSDT", "LPTUSDT", "LQTYUSDT",
        "LSKUSDT", "LTCUSDT", "LUMIAUSDT", "LUNA2USDT", "LYNUSDT", "MAGICUSDT", "MAGMAUSDT", "MANAUSDT",
        "MANTAUSDT", "MANTRAUSDT", "MARSCOINUSDT", "MASKUSDT", "MAVIAUSDT", "MAVUSDT", "MEGAUSDT", "MELANIAUSDT",
        "MEMEUSDT", "MERLUSDT", "METISUSDT", "METUSDT", "MEUSDT", "MEWUSDT", "MINAUSDT", "MIRAUSDT",
        "MITOUSDT", "MMTUSDT", "MOCAUSDT", "MONUSDT", "MOODENGUSDT", "MORPHOUSDT", "MOVEUSDT", "MOVRUSDT",
        "MTLUSDT", "MUBARAKUSDT", "MUSDT", "MYXUSDT", "NAORISUSDT", "NEARUSDT", "NEIROUSDT", "NEOUSDT",
        "NEWTUSDT", "NIGHTUSDT", "NILUSDT", "NMRUSDT", "NOMUSDT", "NOTUSDT", "NXPCUSDT", "OGNUSDT",
        "OGUSDT", "ONDOUSDT", "ONEUSDT", "ONGUSDT", "ONTUSDT", "ONUSDT", "OPENUSDT", "OPGUSDT",
        "OPNUSDT", "OPUSDT", "ORCAUSDT", "ORDERUSDT", "ORDIUSDT", "OUSDT", "PARTIUSDT", "PAXGUSDT",
        "PENDLEUSDT", "PENGUUSDT", "PEOPLEUSDT", "PHAROSUSDT", "PHAUSDT", "PIEVERSEUSDT", "PIPPINUSDT", "PIXELUSDT",
        "PLAYUSDT", "PLUMEUSDT", "PNUTUSDT", "POLUSDT", "POLYXUSDT", "PONSUSDT", "POPCATUSDT", "PORTALUSDT",
        "POWERUSDT", "POWRUSDT", "PRLUSDT", "PROMPTUSDT", "PROMUSDT", "PROVEUSDT", "PTBUSDT", "PUMPBTCUSDT",
        "PUMPUSDT", "PUNDIXUSDT", "PYTHUSDT", "QNTUSDT", "QTUMUSDT", "QUSDT", "RAREUSDT", "RAVEUSDT",
        "RAYSOLUSDT", "RECALLUSDT", "REDUSDT", "RENDERUSDT", "RESOLVUSDT", "REUSDT", "REZUSDT", "RIFUSDT",
        "RIVERUSDT", "RLCUSDT", "ROBOUSDT", "RONINUSDT", "ROSEUSDT", "RPLUSDT", "RSRUSDT", "RUNEUSDT",
        "RVNUSDT", "SAFEUSDT", "SAGAUSDT", "SAHARAUSDT", "SANDUSDT", "SANTOSUSDT", "SAPIENUSDT", "SCRUSDT",
        "SEIUSDT", "SENTUSDT", "SFPUSDT", "SHELLUSDT", "SIGNUSDT", "SIRENUSDT", "SKLUSDT", "SKRUSDT",
        "SKYAIUSDT", "SKYUSDT", "SLPUSDT", "SLXUSDT", "SNXUSDT", "SOLUSDT", "SOLVUSDT", "SOMIUSDT",
        "SONICUSDT", "SOONUSDT", "SOPHUSDT", "SPACEUSDT", "SPELLUSDT", "SPKUSDT", "SPORTFUNUSDT", "SPXUSDT",
        "SQDUSDT", "SSVUSDT", "STABLEUSDT", "STARUSDT", "STBLUSDT", "STEEMUSDT", "STOUSDT", "STRKUSDT",
        "STXUSDT", "SUIUSDT", "SUNUSDT", "SUPERUSDT", "SUSDT", "SUSHIUSDT", "SWARMSUSDT", "SXTUSDT",
        "SYNUSDT", "SYRUPUSDT", "TACUSDT", "TAGUSDT", "TAIKOUSDT", "TAKEUSDT", "TAOUSDT", "TAUSDT",
        "THETAUSDT", "THEUSDT", "TIAUSDT", "TLMUSDT", "TNSRUSDT", "TOSHIUSDT", "TOWNSUSDT", "TRADOORUSDT",
        "TRBUSDT", "TREEUSDT", "TRIAUSDT", "TRUMPUSDT", "TRUSTUSDT", "TRUTHUSDT", "TRXUSDT", "TSTUSDT",
        "TURBOUSDT", "TURTLEUSDT", "TUSDT", "TUTUSDT", "TWTUSDT", "UAIUSDT", "UBUSDT", "UMAUSDT",
        "UNIUSDT", "USDCUSDT", "USELESSUSDT", "USTCUSDT", "USUALUSDT", "USUSDT", "VANAUSDT", "VELODROMEUSDT",
        "VELVETUSDT", "VETUSDT", "VIRTUALUSDT", "VTHOUSDT", "VVVUSDT", "WALUSDT", "WAXPUSDT", "WCTUSDT",
        "WETUSDT", "WIFUSDT", "WLDUSDT", "WLFIUSDT", "WOOUSDT", "WUSDT", "XAIUSDT", "XANUSDT",
        "XAUTUSDT", "XLMUSDT", "XMRUSDT", "XNYUSDT", "XPINUSDT", "XPLUSDT", "XRPUSDT", "XTZUSDT",
        "XVGUSDT", "XVSUSDT", "YBUSDT", "YFIUSDT", "YGGUSDT", "ZAMAUSDT", "ZBTUSDT", "ZECUSDT",
        "ZENUSDT", "ZEREBROUSDT", "ZESTUSDT", "ZETAUSDT", "ZILUSDT", "ZKCUSDT", "ZKPUSDT", "ZKUSDT",
        "ZORAUSDT", "ZROUSDT", "ZRXUSDT",
    ],
    # 装配区间比交易窗口早 9 个月：60 日波动率 / ATR14 / MA50 / DD 窗口都在预热期内收敛
    # （加密装配不支持 bars_start ⇒ 用 trade_start 门槛把预热期信号压成 0，见 signals）
    "period": ["20240101", "20261002"],
    "funding_rate": 0.0001,              # 固定资金费率（per-8h 小数）；pl 可覆盖为真实费率表
    "params": {
        # ================= 交易窗口（预热分离） =================
        "trade_start": "2024-10-03",     # 该时刻之前的 bar 只用于算指标，signal 恒 0
        # ================= 宇宙（每日横截面） =================
        "vol_win": 60,                   # 波动率窗口（根）
        "vol_lo": 0.015,                 # 波动率下界：剔锚定资产（USDC/XAUT/PAXG/BTCDOM）
        "vol_hi": 0.060,                 # 波动率上界：低波动池（加密定标，A 股口径 0.03）
        "adv_win": 30,                   # 流动性窗口（根）
        "adv_min": 2.0e7,                # 30 日均成交额门槛（USDT）
        # ================= 入场（超跌 + 反转确认） =================
        "drop_win": 10,                  # 超跌观察窗（根）
        "drop_min": -0.10,               # 近 drop_win 日跌幅门槛（≤ 该值算超跌）
        "chg_min": 0.05,                 # 反转日涨幅门槛（close/open − 1 ≥）
        "close_pos": 0.35,               # (high−close)/(high−low) ≤ 该值（收盘在区间上部）
        "ma_win": 20,                    # 均线窗口（不远离均线 → 替代 BBI 偏离）
        "ma_dev_max": 0.12,              # |close/ma − 1| ≤ 该值
        "cool_bars": 15,                 # 信号冷却（根）—— 近似"持有期不加仓"（block 无载体）
        # ================= regime（市场状态） =================
        "use_btc_regime": True,          # True = BTC 收盘 > BTC MA50 才允许开新仓
        "regime_ma": 50,
        # ================= 出场（manage，日级确认） =================
        "atr_win": 14,                   # ATR 窗口（简单均值 TR，manage 内现算）
        "atr_stop_mult": 2.0,            # 初始止损：entry − 2×ATR
        "hard_stop_pct": 0.08,           # 硬止损：entry × (1 − 8%)
        "trail_arm": 0.06,               # 盈利 >6% 才启动 ATR 追踪
        "trail_atr": 2.0,                # 追踪止损：peak − 2×ATR
        "expire_bars": 15,               # 到期无条件出场（根 = UTC 日）
        "exit_retry_bars": 15,           # 出场重试窗（根）：触发后**逐日重发** close ——
                                         # 抵消两遍管线的"幻想态 vs 终跑态"入场时序错位
                                         # （A 股 B2 同样有 15 日重试窗，理由不只是跌停）
        "exit_retry_sparse": 10,         # 密集窗之后每 N 根**兜底重发**一次，直到区间末 ——
                                         # 覆盖"终跑实际入场比锚点晚很多"的长尾（0 = 关闭）
        # ================= 组合风控 =================
        "dd_peak_window": 120,           # 滚动回撤窗口（日）
        "dd_liquidate": 0.25,            # 回撤 > 25% → 清仓（0 = 关闭）
        # ================= 仓位（pipeline → 引擎机制） =================
        "max_positions": 3,
        "size_fraction": 0.30,           # 每仓保证金占**可用现金**比例（引擎 frac 语义）
        "leverage": 1.0,                 # 1x：超跌反弹不加杠杆（1x 多单豁免强平）
    },
}

REQUIRES = {
    # manage 要用的 bars 列必须声明（ctx.bars()/code_bars() 只 SELECT 本清单；
    # 缺列 → managed_crypto 侧 fail-closed 报 BadArgs）
    "fields": ["high", "low", "close"],
    "warmup_bars": 0,
}


def signals(ctx):
    """每日横截面：低波动宇宙 ∩ 超跌 ∩ 反转确认 ∩ BTC regime（全部只向后看）。

    输出 `signal ∈ {0,1}`：0→1 边沿 = `buy`（引擎 next_open 成交）、1→0 边沿 = `sell`。
    ⚠️ 加密的 `sell` 是**目标持空**（持多时=平多、空仓时=开空）—— 本策略靠
    `manage(ctx)` 平仓，信号侧的 1→0 只是"不再想持有"，实际出场由 manage 的
    止损/到期决策承担（与 A 股 B2 同理）。
    """
    p = CONFIG["params"]
    vw = int(p["vol_win"])
    aw = int(p["adv_win"])
    dw = int(p["drop_win"])
    mw = int(p["ma_win"])
    rw = int(p["regime_ma"])
    cool = max(1, int(p["cool_bars"]))
    chg_ln = float(np.log1p(p["chg_min"]))
    regime = (f"(btc_close IS NOT NULL AND btc_ma IS NOT NULL AND btc_close > btc_ma)"
              if p.get("use_btc_regime", True) else "TRUE")

    q = f"""
    WITH r AS (
      SELECT ts_code, time, open, high, low, close, amount,
             ln(close / lag(close) OVER (PARTITION BY ts_code ORDER BY time)) AS lr
      FROM bars
    ), w AS (
      SELECT ts_code, time, open, high, low, close, amount, lr,
             count(lr)         OVER wv AS n_lr,
             stddev_samp(lr)   OVER wv AS vol60,
             avg(close)        OVER wm AS ma,
             count(amount)     OVER wa AS n_amt,
             avg(amount)       OVER wa AS adv30,
             lag(close, {dw})  OVER wo AS close_x,
             count(*)          OVER wo AS n_all
      FROM r
      WINDOW wv AS (PARTITION BY ts_code ORDER BY time
                    ROWS BETWEEN {vw} PRECEDING AND CURRENT ROW),
             wm AS (PARTITION BY ts_code ORDER BY time
                    ROWS BETWEEN {mw - 1} PRECEDING AND CURRENT ROW),
             wa AS (PARTITION BY ts_code ORDER BY time
                    ROWS BETWEEN {aw - 1} PRECEDING AND CURRENT ROW),
             wo AS (PARTITION BY ts_code ORDER BY time)
    ), j AS (
      SELECT w.*, b.close AS btc_close, b.ma AS btc_ma
      FROM w
      LEFT JOIN (
        SELECT time, close,
               avg(close) OVER (ORDER BY time
                                ROWS BETWEEN {rw - 1} PRECEDING AND CURRENT ROW) AS ma
        FROM r WHERE ts_code = 'BTCUSDT'
      ) b ON b.time = w.time
    ), raw AS (
      SELECT *,
        (n_lr >= {vw} AND vol60 BETWEEN {float(p['vol_lo'])} AND {float(p['vol_hi'])}
         AND n_amt >= {aw} AND adv30 >= {float(p['adv_min'])}) AS in_univ,
        (n_all > {dw} AND close_x IS NOT NULL AND close / close_x - 1 <= {float(p['drop_min'])}) AS c_drop,
        (close > open) AS c_yang,
        (lr IS NOT NULL AND lr >= {chg_ln}) AS c_chg,
        ((high - close) <= {float(p['close_pos'])} * nullif(high - low, 0)) AS c_pos,
        (ma IS NOT NULL AND abs(close / ma - 1) <= {float(p['ma_dev_max'])}) AS c_ma,
        (time >= TIMESTAMP '{p['trade_start']}') AS c_window
      FROM j
    ), s AS (
      SELECT *, (in_univ AND c_drop AND c_yang AND c_chg AND c_pos AND c_ma AND c_window)::INT AS s_raw
      FROM raw
    ), st AS (
      -- 信号**保持 {cool} 根**（= 冷却窗）：① 一次入场只产生一个 0→1 边沿 ⇒ 持有期内不再
      -- 加仓（替代 A 股 `ctx.block_entries` —— 加密侧 blocks 恒空、无载体）；② 保持期结束后
      -- signal 落回 0，产生的 sell 边沿**不会**进 decisions（`merge` 只保留 entries 的 buy 行）
      -- ⇒ 不存在"空仓 sell 变开空"的风险。
      SELECT *, max(s_raw) OVER (PARTITION BY ts_code ORDER BY time
                    ROWS BETWEEN {cool - 1} PRECEDING AND CURRENT ROW) AS signal
      FROM s
    )
    SELECT ts_code, time,
           CASE WHEN {regime} THEN signal ELSE 0 END AS signal
    FROM st
    ORDER BY ts_code, time
    """
    return ctx.sql_signal(q)


def _atr_of(ctx, sym, day, win):
    """该标的在 `day`（含）之前最后一根的 ATR（TR 的简单均值）。

    ⚠️ 与 A 股 `atr_14`（`ducklake_ind` 的 Rust 口径）**不是同一实现** —— 加密没有指标库，
    这里在 manage 内现算，口径为 `mean(max(H−L, |H−PC|, |L−PC|), win)`。
    只取 `t <= day` 的行 ⇒ 无前视（A 股原型用锚点前瞻推演整段，本版是逐事件实时）。
    """
    b = ctx.code_bars(sym)
    if b is None or len(b) == 0:
        return None
    b = b.sort_values("t").reset_index(drop=True)
    c = b["close"].astype(float)
    h = b["high"].astype(float)
    lo = b["low"].astype(float)
    pc = c.shift(1)
    tr = pd.concat([(h - lo), (h - pc).abs(), (lo - pc).abs()], axis=1).max(axis=1)
    atr = tr.rolling(int(win), min_periods=int(win)).mean()
    m = b["t"].astype(str).str.slice(0, 10) <= str(day)[:10]
    if not bool(m.any()):
        return None
    v = atr[m].iloc[-1]
    return None if pd.isna(v) else float(v)


def manage(ctx):
    """出场与风控（逐事件：持仓时刻 ∪ 每个 UTC 日）。

    出场序（与原版同构，去掉加密不存在的机制）：
      ① 初始止损 = min(entry×(1−hard_stop_pct), entry − atr_stop_mult×ATR)
      ② 盈利 > trail_arm 后 ATR 追踪：stop = max(stop, peak − trail_atr×ATR, 硬止损位)
      ③ close ≤ stop → 全平（加密无涨跌停，无重试窗）
      ④ 持仓满 expire_bars 个 UTC 日 → 到期全平
      ⑤ 组合滚动回撤 > dd_liquidate → 清仓
    ⚠️ 加密 `ctx.close()` **恒全平**（不支持部分止盈），故 A 股的"12% 卖半 → 保本抬损"
    一步被删除；保本效果改由 ATR 追踪在 trail_arm 之后提供。
    """
    p = CONFIG["params"]
    S = ctx.st.setdefault("b2", {"pos": {}})
    day = str(ctx.today)[:10]

    # ---------- ①~④ 逐持仓 ----------
    for sym in list(ctx.held):
        q = ctx.pos(sym)
        if q is None or str(q["direction"]) != "long":
            continue                    # 本版只做多（做空需框架扩展，见文件头）
        entry = float(q["entry_price"])
        mark = float(q["mark_price"])
        if entry <= 0.0:
            continue
        st = S["pos"].get(sym)
        if st is None:
            atr = _atr_of(ctx, sym, day, p["atr_win"]) or 0.0
            stop = entry * (1.0 - float(p["hard_stop_pct"]))
            if atr > 0.0:
                stop = min(stop, entry - float(p["atr_stop_mult"]) * atr)
            st = {"peak": entry, "stop": stop, "atr": atr, "bars": 0, "last_day": day}
            S["pos"][sym] = st
        if st.get("last_day") != day:   # 一天只计一根（事件轴同时含持仓时刻与日结）
            st["bars"] = int(st["bars"]) + 1
            st["last_day"] = day
        if mark > st["peak"]:
            st["peak"] = mark
        pnl = mark / entry - 1.0
        if pnl > float(p["trail_arm"]) and st["atr"] > 0.0:
            st["stop"] = max(st["stop"],
                             st["peak"] - float(p["trail_atr"]) * st["atr"],
                             entry * (1.0 - float(p["hard_stop_pct"])))
        # ---- 出场判定：首次触发后记住原因，并在**重试窗内逐日重发** ----
        #
        # 🔴 为什么必须重发（2026-10-03 实测修的真缺陷）：两遍管线的 manage 读的是
        #    **冻结参考态**（首轮"幻想撮合"，不限槽位），而终跑受 `max_positions` 限制 ⇒
        #    同一标的的实际入场日可能比幻想态晚很多（实测 BEAMXUSDT 晚 25 天、
        #    STXUSDT 晚 **6 个月**）⇒ 只在"触发日"发一条 close 会落在"尚未持有"的日期，
        #    被 `reduce_only` 拒单 → 剪枝删除 → **仓位永远不平**（实测 BEAMX 持有 696 天、
        #    −86%，STX −59%，直接把组合拖到最大回撤 69.6%）。
        #    A 股 B2 的出场计划带 15 日重试窗（原理由是跌停卖不出），**同时**承担了这个
        #    时序容错职责 —— 加密虽然无涨跌停，但重试窗不能省。
        if mark <= st["stop"]:
            st["why"] = "止损 %+.1f%%" % (pnl * 100.0)
        elif int(st["bars"]) >= int(p["expire_bars"]):
            st["why"] = "到期 %+.1f%%" % (pnl * 100.0)
        if st.get("why") is not None:
            fire = st.get("fire_bar")
            if fire is None:                     # 首次触发的持仓根数 = 密集窗起点
                fire = int(st["bars"])
                st["fire_bar"] = fire
            ago = int(st["bars"]) - fire
            dense = int(p["exit_retry_bars"])
            sparse = int(p["exit_retry_sparse"])
            # 密集窗内逐日发；之后每 sparse 天兜底发一次，**直到区间末** —— 锚点状态
            # （首轮幻想态，只喂买入）里持仓永不结束，故这等价于"覆盖整个可能持有期"。
            due = (ago < dense) or (sparse > 0 and ago % sparse == 0)
            if due and st.get("last_emit") != day:   # 同一天只发一次（事件轴含持仓时刻+日结）
                ctx.close(sym, reason=str(st["why"]))
                st["n"] = int(st.get("n", 0)) + 1
                st["last_emit"] = day

    # ---------- ⑤ 组合滚动回撤清仓（原版 on_risk 的加密等价物） ----------
    if float(p["dd_liquidate"]) > 0.0:
        rows = S.get("eqrows")
        if rows is None:                 # 权益数组缓存（逐事件重取 DataFrame + copy 太贵）
            eq = ctx.equity()
            if eq is None or len(eq) == 0:
                rows = []
            else:
                # 🔴 **date 列必须走 `astype(str).tolist()` 而不是 `.to_numpy()`**
                # （2026-10-03 实测踩坑）：加密 `equity.date` 是 VARCHAR → pandas 3.x 的
                # `str` dtype → `.to_numpy()` 得到 **object** 数组，其逐元素比较/归约在
                # 受限命名空间（白名单 builtins、**无 `__import__`**）里会触发库内部 import
                # ⇒ `KeyError: '__import__'`，manage **首个事件即崩**。
                # A 股 `b2_lowvol` 同样的 `.to_numpy()` 写法能跑，是因为那边 date 是 DATE
                # → numpy **datetime64**（C 层比较，不 import）—— 这是两域的真实差异。
                rows = list(zip(eq["date"].astype(str).tolist(),
                                eq["equity"].to_numpy(dtype=float).tolist()))
            S["eqrows"] = rows
        hist = [r for r in rows if r[0] <= day]
        hist = hist[-int(p["dd_peak_window"]):]
        if hist:
            mx = max(r[1] for r in hist)
            cur = hist[-1][1]
            if mx > 0.0:
                dd = (mx - cur) / mx
                if dd > float(p["dd_liquidate"]):
                    ctx.close_all(reason="风控清仓(DD %.0f%%)" % (dd * 100.0))
                    S["pos"].clear()
