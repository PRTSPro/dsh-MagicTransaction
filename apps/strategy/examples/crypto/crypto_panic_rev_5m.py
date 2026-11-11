# -*- coding: utf-8 -*-
r"""crypto_panic_rev_5m.py — 加密永续 5m「恐慌反转」（A股 恐慌反转.py 的加密移植 + 移植失败的实证）

## 移植来源
G:\CHESHI\strategies\恐慌反转.py（A股 v11，2020-01~2026-08：夏普 0.66 / +58.6% / MDD −23.8%）。
A股版四要素：① 连续 N 天「放量阴线」（恐慌累积）② 次日「阳线确认」（不接飞刀）
③ RSI6<30（超卖门槛）④ 非对称出场：亏损侧 −5% 快砍 / 盈利侧 +8% 后转追踪 5% / 持 3 日到期。

## 🔴 移植实测（研究层 40 只 PIT 池 × 2023-01~2026-10，1585 万根 5m，成本 12bp）
四要素里**只有「超卖门槛」与「跌后均值回复」这一层逻辑成立**，其余三个是**负增量**：

| A股要素 | 加密 5m 实测 | 结论 |
|:--|:--|:--|
| 连续 N 根放量阴线 | 纯 streak（N=2/3/4/5）逐档净 ≈ −10bp ~ −3bp（≈ 只等于成本，毛 edge≈0） | 否 |
| 同跌幅下「多根连续」vs「单根」 | 跌2~3%：1根 72.6bp > 2~3根 53.1bp；跌3~5%：1根 126.3bp > 2~3根 70.1bp | 否（更差） |
| 放量（事件集内量比分位） | Q1 206bp / Q2 113 / Q3 195 / Q4 133 / Q5 67bp ⇒ 量比越高越差 | 否（反向） |
| 阳线确认（等一根阳线再进） | 确认后样本 62%，但进场价被抬高 ⇒ 同持有期净收益低于不确认 | 否 |
| 超卖门槛 BB(120,2σ) | 143bp → 225bp@h48；按日聚类 t=9.2 | 是（有效） |
| 非对称出场（快砍+追踪） | **逐笔均值**：同批 6,145 笔配对，纯时间 +142.9bp vs 快砍3%+盈2%追1.5% +50.0bp ⇒ 配对差 −92.9bp（朴素 t=11.87）<br>**组合风险调整（引擎，990 天）**：纯时间 **夏普 1.150 / MDD 24.72%** vs 非对称 **夏普 1.869 / MDD 9.57%** | ✅ **成立，且是胜负手** |

⇒ 策略取「单根暴力错位（跌≥2%）+ 波动率归一化超卖（BB 120,2σ）+ A股式非对称出场」，
其余三要素保留为可开关参数（vol_mode / require_confirm / exit_mode="time"），
以便任何时点重现上表 —— 默认关闭是因为引擎实测亏钱，不是因为没实现。

## 🔴 必须写在最前面的方法论教训（2026-10-23）
「非对称出场亏钱」是**逐笔均值口径**的结论，被**引擎组合口径**推翻：
快砍止损砍掉逐笔均值（−92.9bp/笔）的同时也砍掉了**左尾**（MDD 24.72% → 9.57%），
组合风险调整后反而大幅变好（夏普 1.150 → 1.869）。
⇒ 逐笔均值不是风控指标；判定出场设计必须看**组合夏普 / MDD**。
这也正是 A 股版值得借鉴之处：它把「快砍 + 慢放赢 + 到期兜底」写成了**结构**，而不是调参。

## 事件与出场口径
- 触发：本根跌幅 r1 <= -drop_thr 且 close <= MA(bb_w) - bb_k·σ(bb_w)（超卖）
- 入场：决策落在触发根 → 引擎 next_open 撮合（次根开盘），与 A股版「T+1 买入」同构
- 出场：exit_mode="time" ⇒ 持有 hold_bars 根后决策平仓（成交在下一根开盘）；
        exit_mode="asym" ⇒ A股式三分支：亏损侧 sl 快砍 / 浮盈达 arm 后按 trail 追踪 / hold_bars 到期
- 不重叠：同一标的上一笔出场后才允许下一笔（递归贪心，与 crypto_scalp_bracket_5m 同法）
- 仓位：weight 列 = 目标名义/权益（契约 v7）；更深的错位 prio 更小 ⇒ 稀缺槽位优先给最深的错位

## 与既有 crypto_scalp_bracket_5m 的关系（诚实交代）
它（已归档）是「2% 急跌 + BB + 3% 灾备止损 + 持40根 + 10x」。本策略的实质差异：
① 出场完全不设止损（实测快砍对同批事件是 −93bp/笔，灾备止损同样砍的是右尾）；
② 用 weight 表达仓位（不靠 10x 杠杆凑名义）；
③ 资金费走 funding="live"（库里真实费率表）—— 这正是那批策略被归档的根因（指向工作区临时 parquet）。

## 杠杆与仓位（2026-10-23 引擎加固后重定；本节 = 冻结口径）

- 🔴 **2026-11-05 修契约漂移（REQ-20261105-24）**：引擎已于 2026-11-02 移除 `notional_lev`
  （老板裁决 A —— 它名字里有 "lev" 却不是杠杆，是 `weight` 的乘数）。原口径
  「名义 = 权益 × weight(0.15) × notional_lev(1.25)」**等价改写**为 **`weight = 0.1875`**：
  `0.15 × 1.25` 在 IEEE754 下**恰好等于** 0.1875（`0x1.8p-3`，无近似）⇒ 名义 = 权益 × 0.1875，
  与旧口径**同一敞口**；保证金 = 名义 / leverage(2.0) ⇒ 单槽保证金 = 权益 9.375%。
  （改写前本文件被策略层 `fail-closed` 拒跑 → `[bad_args]`；等价性对拍见该 REQ 的交付留痕。）
- **杠杆只放大名义，不改变"保证金÷名义"的换算**：1x 与 10x 在**同名义**下盈亏相同；
  放大收益靠的是抬 `weight`（= 目标名义倍数），而 1.25x 敞口是本策略实测的**唯一合规上限**：

  | 杠杆 | 总收益 | 夏普 | MDD | 强平 |
  |--:|--:|--:|--:|--:|
  | 1.00x（保守档） | +114.05% | 1.867 | 9.57% | 0 |
  | **1.25x（默认）** | **+207.54%*** | **1.885** | **18.43%** | **0** |
  | 1.50x | +111.36% | 1.054 | 35.79% | 5 |
  | 2.00x | +143.80% | 1.028 | 48.61% | 11 |
  | 5.00x | +251.82% | 1.110 | 83.49% | 31 |

  *1.25x 的 +207.54% 是**止损收紧到 2%** 那一档；同杠杆下 sl3% 为 +151.92%。sl 2% 是杠杆下的正确方向
  （止损越浅越不易被插针甩到强平线）：sl2% / 3% / 4% ⇒ 夏普 1.885 / 1.818 / 1.468。

- 🔴 **资金上限 ≈ 16,000 USDT**（不是 2 万）：容量判据 = 单笔名义 / 标的 5m 成交额 ≤ 5%。
  1.25x 下单笔名义 = 权益 × 0.1875 ⇒ 权益 1.6 万时约 3,000 USDT，对应 5m 成交额 ≥ 6 万。
  资金再大就必须缩池到流动性前若干名，否则冲击成本吃掉 edge（引擎未建模冲击）。

- **强平成交价必须用 liqprice**：缺省 extreme 按 bar 最低价成交，实测比理论爆仓价多亏 29%~55%，
  会把 1.5x 以上的回撤系统性放大（同一窗口 2x：extreme 破产 / liqprice +143.80%）。

- **成本不在本文件里钉**（\`taker_rate\` 等只能走 CLI/pl）。正式复现请显式传：
  \`--taker-rate 0.0005 --maker-rate 0.0002 --slippage 0.0005\`
  —— 引擎缺省已被改为 4bp/2%（未同步 docs），不传会得到不可比读数。

## 已知未建模项（必须与报告一起读）
1. 成交价假定 = 次根开盘。触发根是暴力 bar，真实可成交价大概率更差；研究层 12bp 成本对
   「一根 5m 跌 2% 的插针」是乐观假设，引擎缺省 5bp/边滑点同样偏乐观。
2. 池 = 2023H2 流动性前 40（PIT，见 _pool.json）；幸存者偏差只剩「当时在交易、后来是否退市」一层。
3. 5m 频率的「同池等权基准」口径未定（管道按每根 bar 收益堆叠，与短持有策略不是同一敞口）
   ⇒ 报告用同池 buy&hold + BTC buy&hold 两个自建基准，并显式标注。
"""

CONFIG = {
    "name": "crypto_panic_rev_5m",
    "market": "crypto",
    "freq": "5min",              # 必须与 bars 粒度一致（crypto:5m → 5min）
    "bars": "crypto:5m",
    "bars_start": "20240101",    # BB(120) 预热；交易从 trade_start 起
    "universe": ["crypto:BTCUSDT,ETHUSDT,SOLUSDT,XRPUSDT,DOGEUSDT,LINKUSDT,TRBUSDT,BCHUSDT,BNBUSDT,LTCUSDT,1000PEPEUSDT,OPUSDT,ADAUSDT,ARBUSDT,AVAXUSDT,SUIUSDT,APEUSDT,1000SHIBUSDT,RUNEUSDT,APTUSDT,INJUSDT,DYDXUSDT,GALAUSDT,FILUSDT,ETCUSDT,DOTUSDT,CFXUSDT,CRVUSDT,ATOMUSDT,NEARUSDT,UNIUSDT,MASKUSDT,AAVEUSDT,GMTUSDT,LDOUSDT,SANDUSDT,AXSUSDT,FETUSDT,COMPUSDT,STXUSDT"],
    "period": ["20240201", "20261019"],
    "funding": "live",           # 库里真实费率表（不是临时 parquet）—— 归档根因不重演
    "params": {
        "drop_thr": 0.02,        # 单根跌幅门槛
        "bb_w": 120,             # 超卖窗口（5m ⇒ 120 根 = 10 小时）
        "bb_k": 2.0,             # 超卖倍数；0 = 关闭超卖门槛
        "trade_start": "2024-02-01",
        "hold_bars": 12,         # 纯时间出场（持有 12 根 = 1 小时）
        # "asym" = A股式三分支（2026-10-23 引擎实测最优：夏普 1.869 / MDD 9.57%）
        # "time" = 纯时间出场（逐笔均值更高，组合夏普只 1.150 / MDD 24.72% ⇒ 仅作对照）
        "exit_mode": "asym",
        # 🔴 2026-10-24 老板拍板：**sl 由 2% 改 3%**（用一点收益换回撤余量）。
        # 起因：滚动/真 OOS 复核发现 sl=2% 是**全窗口 in-sample** 选出来的，而 1.25x 档下
        # MDD 18.43% 距 −20.41% 合格线只剩 **1.98pp**；sl=3% 把余量拉到约 **8.5pp**
        # （代价：同杠杆全窗收益 +207.54% → +151.92%、夏普 1.885 → 1.818）。
        # ⚠️ 改完必须重跑读数（本文件注释里的 2% 档数字是旧口径的，别沿用）。
        "sl": 0.03,              # 仅 asym：亏损侧快砍（老板 2026-10-24 定 3%）
        "arm": 0.02,             # 仅 asym：浮盈达 2% 后转追踪
        "trail": 0.015,          # 仅 asym：追踪回撤幅度
        # 🔴 2026-11-05：`weight` 吸收了原 `notional_lev` —— 0.15 × 1.25 = 0.1875（恰好相等，非近似）。
        "weight": 0.1875,        # 单笔目标名义 / 权益（= 旧 weight×notional_lev；上限 1.0，契约 v7）
        # ── 杠杆与仓位（2026-10-23 引擎加固后按实测重定）──────────────────────────
        # 名义 = 权益 x weight；保证金 = 名义 / leverage。
        # 1.25x = 本轮实测唯一「放大收益且守住 MDD ≤ 20.41%」的档：
        #   +207.54% / 夏普 1.885 / MDD 18.43% / 强平 0（sl 2%）
        # 1.0 = 保守档（+114.05% / 1.867 / MDD 9.57%，MDD 余量大 10.84pp）。
        # 🔴 超过 1.25x 全部破线：1.5x MDD 35.79% / 2x 48.61% / 5x 83.49%（强平次数随杠杆非线性上升）。
        # 🔴 2026-11-01 机制对齐（老板要求「定义要和真实交易一致」）：原 `leverage: 1.25`
        #    **币安设不上去** —— `POST /fapi/v1/leverage` 的 leverage 是 1..该合约上限的**整数**。
        #    上面 1.0/1.25/1.5 三档的阶梯读数因此**不可执行**（只有 1/2/5 三档是真能设的），已作废。
        #    敞口不动（单槽名义仍是权益 ×18.75%），交易所杠杆取**能撑住该敞口的最小整数 2**：
        #    lev=1 时保证金 = 名义 = 1.25×权益 > 权益，物理上开不出来。
        #    ⚠️ 代价：lev 1.25→2 让每仓保证金从 100% 权益降到 62.5% ⇒ **强平距离变近**（读数需重跑）。
        "leverage": 2.0,
        # 🔴 `notional_lev` 已于 2026-11-02 随引擎移除（策略层现 fail-closed 拒跑）——
        #    它的放大作用已折进上面的 `weight`（0.15×1.25 ⇒ 0.1875），别再加回来。
        "max_positions": 6,      # 6 槽：8 槽 MDD 28.84% 破线；想降回撤到 4 槽（MDD 11.30% / 夏普 1.946）
        # ── 真实约束（引擎 2026-10-23 新增；开着才叫"能下得出去"）─────────────
        # 逐标的杠杆上限（超限拒单点名）+ 下单规则（step/tick/minNotional）：
        # 关掉 = 回测数字来自一个真实下不出去的配置。元数据由
        # scripts\v2\落地\加密杠杆与下单规则.py 生成。
        "leverage_brackets": r"E:\A-data\报告\元数据\crypto\leverage_brackets.json",
        "symbol_filters": r"E:\A-data\报告\元数据\crypto\symbol_filters.json",
        # 强平：成交价用"判据自洽的爆仓价"（最接近交易所）。缺省 extreme 按 bar 最低价成交，
        # 实测多亏 29%~55%，会把杠杆档的回撤系统性放大。
        "liq_trigger": "liqprice",
        "liq_fee_fallback": "exchange_worst",   # 档位表未覆盖时用实测最坏费率，不按 0 糊
        "liq_partial": 1,                       # 部分强平（能自愈就减到自愈点，否则整笔）
        "liq_partial_buffer": 0.05,
        "depth_prio": 1,         # 1 = 同刻多事件时更深的错位优先成交（prio 升序先执行）
        # 市场闸门（regime）：BTC 收盘在其 MA(btc_ma 根) 之下时不接新仓。
        # 借鉴自同域已验证做法（crypto_trend_daily 的市场闸门）；目的是压"边跌边抄"的尾部回撤。
        "btc_gate": 0,           # 0 = 关；1 = 只在 BTC 位于 MA 之上时开仓
        "btc_ma": 288,           # 5m ⇒ 288 根 = 1 天
        "vol_mode": "off",       # off | up | low —— 实测 up 反向，默认关
        "vol_mult": 1.5,
        "require_confirm": 0,    # 1 = 等一根阳线再进（实测负增量）
        "rsi_max": 0.0,          # >0 时附加 RSI14 门槛（实测不单调，默认关）
        "rsi_win": 14,
    },
}

REQUIRES = {"fields": [], "warmup_bars": 0}


def _sql(p):
    drop = float(p["drop_thr"]); hold = int(p["hold_bars"])
    bbw = int(p["bb_w"]); bbk = float(p["bb_k"])
    start = str(p["trade_start"])
    mode = str(p.get("exit_mode", "time"))
    sl = float(p["sl"]); arm = float(p["arm"]); trail = float(p["trail"])
    vm = str(p.get("vol_mode", "off")); vmult = float(p.get("vol_mult", 1.5))
    confirm = int(p.get("require_confirm", 0))
    btc_gate = int(p.get("btc_gate", 0)); btc_ma = int(p.get("btc_ma", 288))
    rsi_max = float(p.get("rsi_max", 0.0)); rsi_w = int(p.get("rsi_win", 14))
    if hold < 1:
        raise ValueError("hold_bars 须 >=1，得到 %s" % hold)
    if mode not in ("time", "asym"):
        raise ValueError("exit_mode 须为 time|asym，得到 %s" % mode)
    if mode == "asym" and not (0 < sl < 0.2):
        raise ValueError("sl 须在 (0,0.2)，得到 %s" % sl)

    bb_cols = ""; bb_cond = "TRUE"
    if bbw > 1 and bbk > 0:
        bb_cols = (",\n             avg(close) OVER (PARTITION BY ts_code ORDER BY time"
                   " ROWS BETWEEN %d PRECEDING AND CURRENT ROW) AS ma_bb,"
                   "\n             stddev_samp(close) OVER (PARTITION BY ts_code ORDER BY time"
                   " ROWS BETWEEN %d PRECEDING AND CURRENT ROW) AS sd_bb" % (bbw - 1, bbw - 1))
        bb_cond = "(sd_bb > 0 AND close <= ma_bb - %s * sd_bb)" % bbk
    vol_col = ""; vol_cond = "TRUE"
    if vm in ("up", "low"):
        vol_col = (",\n             amount / nullif(avg(amount) OVER (PARTITION BY ts_code ORDER BY time"
                   " ROWS BETWEEN 20 PRECEDING AND 1 PRECEDING), 0) AS vrat")
        vol_cond = ("(vrat >= %s)" % vmult) if vm == "up" else ("(vrat < %s)" % vmult)
    rsi_col = ""; rsi_cond = "TRUE"
    if rsi_max > 0:
        rsi_col = (",\n             (100.0 * avg(CASE WHEN r1 > 0 THEN r1 ELSE 0 END) OVER ("
                   "PARTITION BY ts_code ORDER BY time ROWS BETWEEN %d PRECEDING AND CURRENT ROW)"
                   " / nullif(avg(abs(r1)) OVER (PARTITION BY ts_code ORDER BY time"
                   " ROWS BETWEEN %d PRECEDING AND CURRENT ROW), 0)) AS rsi" % (rsi_w - 1, rsi_w - 1))
        rsi_cond = "(rsi IS NOT NULL AND rsi < %s)" % rsi_max
    W = "OVER (PARTITION BY ts_code ORDER BY time)"
    BAR_MIN = 5   # 5m 栅格：固定时长 = 根数 x 5 分钟（修复 DEF-20261027-10 前视）
    if confirm:
        entry_time = "lead(time, 1) " + W
        entry_px = "lead(open, 2) " + W
        confirm_cond = "next_yang"      # 在 base 里先算成列（窗口函数不能进 WHERE）
        # 确认版的持有期从**确认根**起算（否则实际只持 hold-1 根 —— 2026-10-23 验收指出）
        extra_cols = (",\n             lead(close > open, 1) " + W + " AS next_yang")
        exit_min = (hold + 1) * BAR_MIN
    else:
        entry_time = "time"
        entry_px = "lead(open, 1) " + W
        confirm_cond = "TRUE"
        extra_cols = ""
        exit_min = hold * BAR_MIN

    head = """
    WITH RECURSIVE base AS (
      SELECT ts_code, time, open, high, low, close,
             close / lag(close, 1) %(W)s - 1.0 AS r1%(bb)s%(vol)s%(rsi)s%(x)s
      FROM bars
    ), s AS (
      SELECT *, %(ep)s AS entry_px, %(et)s AS entry_time,
             time + INTERVAL '%(exm_min)d minutes' AS exit_max_time
      FROM base
    ), cand AS (
      SELECT ts_code, entry_time AS trig_time, entry_px, exit_max_time, r1 AS drop_r
      FROM s
      WHERE r1 <= -%(drop)s
        AND %(bbc)s AND %(vc)s AND %(rc)s AND (%(cc)s)
        AND entry_px IS NOT NULL AND exit_max_time IS NOT NULL
        AND entry_time >= TIMESTAMP '%(start)s'
    ),""" % dict(bb=bb_cols, vol=vol_col, rsi=rsi_col, ep=entry_px, et=entry_time,
                 hold=hold, drop=drop, bbc=bb_cond, vc=vol_cond, rc=rsi_cond,
                 cc=confirm_cond, start=start, W=W, x=extra_cols,
                 exm_min=exit_min)
    if btc_gate:
        # BTC regime 闸门：只保留 BTC 位于 MA(btc_ma) 之上的事件。LEFT JOIN 避免缺 BTC 时整表空。
        head = head.replace(
            "    ), cand AS (",
            "    ), btc AS (\n"
            "      SELECT time, close > avg(close) OVER (ORDER BY time\n"
            "                 ROWS BETWEEN %d PRECEDING AND CURRENT ROW) AS bull\n"
            "      FROM bars WHERE ts_code = 'BTCUSDT'\n"
            "    ), cand AS (" % (btc_ma - 1))
        head = head.replace(
            "SELECT ts_code, entry_time AS trig_time, entry_px, exit_max_time, r1 AS drop_r\n      FROM s",
            "SELECT s.ts_code, s.entry_time AS trig_time, s.entry_px, s.exit_max_time, s.r1 AS drop_r\n"
            "      FROM s LEFT JOIN btc bt ON bt.time = s.entry_time")
        head = head.replace("      WHERE r1 <= -", "      WHERE coalesce(bt.bull, TRUE) AND r1 <= -")

    if mode == "time":
        solve = """
    solved AS (
      SELECT ts_code, trig_time, entry_px, drop_r, exit_max_time AS ex_time FROM cand
    ),"""
    else:
        solve = """
    scan AS (
      SELECT ck.ts_code, ck.trig_time, ck.entry_px, ck.drop_r, ck.exit_max_time, bb.time AS bar_time,
             (bb.low <= ck.entry_px * (1 - %(sl)s)) AS hit_sl,
             (max(bb.high) OVER (PARTITION BY ck.ts_code, ck.trig_time ORDER BY bb.time
                 ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) >= ck.entry_px * (1 + %(arm)s)
              AND bb.close < max(bb.high) OVER (PARTITION BY ck.ts_code, ck.trig_time ORDER BY bb.time
                 ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) * (1 - %(trail)s)) AS hit_tr
      FROM cand ck
      JOIN bars bb ON bb.ts_code = ck.ts_code AND bb.time > ck.trig_time
                  AND bb.time <= ck.exit_max_time
    ), agg AS (
      SELECT ts_code, trig_time, entry_px, drop_r, exit_max_time,
             min(CASE WHEN hit_sl THEN bar_time END) AS t_sl,
             min(CASE WHEN hit_tr THEN bar_time END) AS t_tr
      FROM scan GROUP BY 1,2,3,4,5
    ), solved AS (
      SELECT ts_code, trig_time, entry_px, drop_r,
             coalesce(least(coalesce(t_sl, exit_max_time), coalesce(t_tr, exit_max_time)),
                      exit_max_time) AS ex_time
      FROM agg
    ),""" % dict(sl=sl, arm=arm, trail=trail)

    tail = """
    numbered AS (
      SELECT *, row_number() OVER (PARTITION BY ts_code ORDER BY trig_time) AS rn FROM solved
    ), walk AS (
      SELECT ts_code, rn, trig_time, entry_px, drop_r, ex_time, ex_time AS last_exit, TRUE AS kept
      FROM numbered WHERE rn = 1
      UNION ALL
      SELECT n.ts_code, n.rn, n.trig_time, n.entry_px, n.drop_r, n.ex_time,
             CASE WHEN n.trig_time > w.last_exit THEN n.ex_time ELSE w.last_exit END,
             (n.trig_time > w.last_exit)
      FROM walk w JOIN numbered n ON n.ts_code = w.ts_code AND n.rn = w.rn + 1
    ), final_rows AS (
      SELECT ts_code, trig_time, entry_px, drop_r, ex_time FROM walk WHERE kept
    )
    SELECT ts_code, trig_time AS time, CAST(1 AS INTEGER) AS signal,
           CAST(%(w)s AS DOUBLE) AS weight,
           CAST(CASE WHEN %(dp)d = 1 THEN drop_r ELSE 0 END AS DOUBLE) AS prio
    FROM final_rows
    UNION ALL
    SELECT ts_code, ex_time AS time, CAST(0 AS INTEGER) AS signal,
           CAST(NULL AS DOUBLE), CAST(NULL AS DOUBLE)
    FROM final_rows
    UNION ALL
    SELECT ts_code, min(time) AS time, CAST(0 AS INTEGER) AS signal,
           CAST(NULL AS DOUBLE), CAST(NULL AS DOUBLE)
    FROM bars GROUP BY ts_code
    ORDER BY ts_code, time
    """ % dict(w=float(p["weight"]), dp=int(p.get("depth_prio", 1)))
    return head + solve + tail


def signals(ctx):
    """恐慌反转（加密 5m）：稀疏边沿行（开仓 +1 / 平仓 0），全 SQL 无 pandas。"""
    return ctx.sql_signal(_sql(CONFIG["params"]))

# 🔴 刻意**不定义 manage()**：一旦定义，管线就走两遍路径并要求 --emit-state 逐 bar 持仓
#    （38 标的 × 294,336 bar = 1,118 万行 ⇒ 超 200 万行上限，fail-closed 拒跑）。
#    本策略的出场全部内嵌在 signals 的稀疏边沿里，因此只走单遍路径；这也是 5m 高换手策略
#    在本框架下的正确形态（两遍 manage 在 5m 上还有"参考态失效"的前科，见 crypto_rev_sig_5m）。