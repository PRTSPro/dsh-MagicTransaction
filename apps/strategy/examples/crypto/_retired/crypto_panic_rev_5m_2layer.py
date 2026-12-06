# -*- coding: utf-8 -*-
r"""crypto_panic_rev_5m_2layer.py — 加密永续 5m「恐慌反转」· 两层 + 分层杠杆（**正式注册 2026-10-24**）

## 结构（两层，各自一套事件参数 / 杠杆 / 资金额度 / 并发封顶）

| 层 | 标的 | 事件门槛 | 止损 | 持有 | 杠杆 | 保证金额度 | 每槽 weight |
|:--|:--|:--|:--|:--|--:|--:|--:|
| 主流层 | BTC/ETH/SOL/BNB/XRP/BCH（6 只） | 单根跌 >=1.5% + BB(120,2sig) | 3% | 12 根 | **5x** | 2 槽 x 20% = 40% | 1.00 |
| 山寨层 | 其余 34 只 | 单根跌 >=2% + BB(120,2sig) | 2% | 12 根 | **3x** | 4 槽 x 15% = 60% | 0.45 |

名义 = 权益 x weight；保证金 = 名义 / 逐笔 leverage（决策带 leverage 列，契约 v7）。
（2026-11-05：原写法「权益 x weight x notional_lev(全局 1.0)」已随引擎移除该键而化简 ——
 `× 1.0` 在 IEEE754 下**逐位恒等**，故删键后行为零变化，见 REQ-20261105-24。）
每层并发各自封顶（主流<=2、山寨<=4），封顶判据只用**已发生的出场时间**，无前视。

## 标的池规则（老板 2026-10-24 定：静态池 + 年度重选）

精选 40 = ① 上市满 365 天（以参考日计） ② 过去 6 个月 quote_volume 前 40。
本次参考日 2024-01-01（回测用，只吃 2023-07~2023-12 数据 + 上市日），成员指纹 sha256[:12]=3522303ae735。
**重选**：每年 1 月首个交易日跑 报告\回测\crypto_panic_rev_5m_2layer\选池_年度重选.py --ref <YYYY>-01-01，
人工核对后写回 CONFIG["universe"]，重跑基线并更新 NOTES。
**防前视**：只用参考日之前的数据；不用任何回测结果；不看未来是否退市。
**为什么是年龄**：四个互不重叠的分段（2023H2 / 训练 / 验证 / OOS）老币 edge 全部高于新币
（+195.5 vs +114.1 / +104.5 vs +63.0 / +66.5 vs +34.2 / +282.8 vs +108.7 bp）；
而老币里「成交额前 40」与「不在前 40」只差 6bp => 排名是为执行容量，不是为 alpha。

## 为什么分两层
主流与山寨波动尺度不同：BTC 单根 5m 跌 2% 约 3sigma（2.7 年 90 次），山寨 6,979 次。
用同一门槛等于给主流设了个永不开门的闸。扩到 6 只主流 + 1.5% 门槛后：样本 144 -> 668（4.6 倍），
单笔毛收益 +71.2bp -> +119.2bp。

## 实测（新引擎缺省 fill_first / liqprice / 真实约束全开 / 成本 5bp / 资金 2 万）

| 段 | 收益 | 夏普 | MDD | 强平 |
|:--|--:|--:|--:|--:|
| 训练 2024-02~2025-04 | +242.01% | 2.090 | **32.74%** | 0 |
| OOS 2025-10~2026-10 | **+134.50%** | 2.147 | **13.02%** | 4 |
| 2026 YTD | **+47.02%** | 1.995 | **13.02%** | 0 |

[!] 必须知道的风险：**2024-02~2025-04 那段 MDD 34.71%，远超老板定的 20.41% 线**；
它在 2025-10 之后的行情里才达标。老板已知情并选择注册。
5x 的强平线只有 -20%（2025-10-10 那种单根 -34%~-75% 的 bar 会打穿），OOS 段共 5 次强平。

## 资金上限
名义 = 权益 x (2x1.00 + 4x0.45) = 权益 x 3.80；保证金 = 权益 x 1.00（正好 100%）。
权益超过约 1.4 万 USDT 后单笔名义会让 5m 参与率突破 5% => 可执行资金上限约 **1.4 万 USDT**。

## 复现命令

```
cd /d E:\A-data\apps
E:\A-data\.venv\Scripts\python.exe -m strategy backtest ^
    --strategy "E:\A-data\apps\strategy\examples\crypto\crypto_panic_rev_5m_2layer.py" ^
    --start 20251001 --end 20261018 --json ^
    --taker-rate 0.0005 --maker-rate 0.0002 --slippage 0.0005
```

（强平次序/判定价走引擎缺省 = fill_first + liqprice；成本必须显式传，引擎缺省 taker 已改成 4bp。）

## 与单层版 crypto_panic_rev_5m 的关系
单层版仍保留（1.25x / hold12：2024-2025 段 MDD 18.43% 达标、2026 段弱）。
两版不是替代关系：单层版是全窗口稳健档，本版是**近期高收益档**，且旧窗口回撤破线。

## 研究副本遗留说明（以下为研究期记录，保留备查）

资本口径（老板 2026-10-24 令：非山寨层 >= 40%）：
  单笔名义 = 权益 x weight_layer（`notional_lev` 恒 1.0，2026-11-05 已删键，见上）
  majors: weight 0.20 x 最多 2 仓 = 名义预算 0.40  (= 40%)
  alts  : weight 0.15 x 最多 4 仓 = 名义预算 0.60  (= 60%)
  => 合计 6 仓 / 1.00 预算；山寨永远吃不到非山寨那 40%。
两层各自一套事件参数（drop_thr / bb_w / bb_k / hold / sl / arm / trail）。
## 2026-12-06 语义修正（Leader 签，已登记 `域演进与审查记录.md`）

基准 SQL 里「逐标的不重叠」原跑在「层并发封顶」**之前**，且用**所有候选**（含随后被 cap 丢弃的）
推进 `last_exit` ⇒ 一个**从未开仓**的事件会挡住同标的的下一笔，与 `_cap_cte` 自己 docstring 写的
「只依赖**已发生**的出场」自相矛盾。现改为**一次递归扫描**（`_cap_cte(name, cap, syms)`）：
只在**接受**时更新 `last_exit` 与层内未平表，与引擎 `intraday.select_entries` 逐条等价。
全期影响（2024-02 起）：触发 1780 → 1811（净 +31，对称差 99 条）。
回归：`apps/live_crypto/tests/test_cap_walk_semantics.py`（修前红、修后绿）。
"""
CONFIG = {
    "name": "crypto_panic_rev_5m_2layer",
    "market": "crypto",
    "freq": "5min",
    "bars": "crypto:5m",
    "bars_start": "20240101",
    "universe": ["crypto:BTCUSDT,ETHUSDT,SOLUSDT,XRPUSDT,TRBUSDT,DOGEUSDT,BCHUSDT,LINKUSDT,AVAXUSDT,LTCUSDT,BNBUSDT,OPUSDT,ADAUSDT,1000SHIBUSDT,INJUSDT,FILUSDT,APEUSDT,DOTUSDT,APTUSDT,RUNEUSDT,DYDXUSDT,COMPUSDT,GALAUSDT,ETCUSDT,CRVUSDT,NEARUSDT,ATOMUSDT,1000LUNCUSDT,XLMUSDT,GMTUSDT,LPTUSDT,MASKUSDT,OGNUSDT,UNIUSDT,AXSUSDT,AAVEUSDT,SANDUSDT,LDOUSDT,SNXUSDT,SUSHIUSDT"],
    "period": ["20240201", "20261019"],
    "funding": "live",
    "params": {
        "trade_start": "2024-02-01",
        "majors": "BTCUSDT,ETHUSDT,SOLUSDT,BNBUSDT,XRPUSDT,BCHUSDT",
        # ── 非山寨层（资本 40%）──
        "majors_drop_thr": 0.015,
        "majors_bb_w": 120,
        "majors_bb_k": 2.0,
        "majors_hold_bars": 12,
        "majors_sl": 0.03,
        "majors_arm": 0.02,
        "majors_trail": 0.015,
        # 老板 2026-10-25 令（定稿）：分层杠杆 —— 主流层 5x、山寨层 3x。
        # 资金（保证金）分配：主流 2 槽 x 20% = 40%；山寨 4 槽 x 15% = 60%。
        # 名义 = 权益 x weight；保证金 = 名义 / 逐笔 leverage（`notional_lev` 已于 2026-11-02 移除，
        # 本策略一直是 1.0 ⇒ 删键行为零变化）。
        # ⇒ weight = 保证金比例 x 层杠杆：主流 0.20x3 = 0.60；山寨 0.15x2 = 0.30。
        "majors_lev": 5.0,
        "majors_weight": 1.00,   # = 0.20 保证金 x 5 倍（契约 weight 上限 1.0，已顶格）
        "majors_cap": 2,         # 2 槽 x 20% = 40% 资金专给非山寨层
        # ── 山寨层（资本 60%）──
        "alts_drop_thr": 0.02,
        "alts_bb_w": 120,
        "alts_bb_k": 2.0,
        "alts_hold_bars": 12,
        "alts_sl": 0.02,
        "alts_arm": 0.02,
        "alts_trail": 0.015,
        "alts_lev": 3.0,
        "alts_weight": 0.45,   # = 0.15 保证金 x 3 倍
        "alts_cap": 4,
        "max_positions": 6,
        "depth_prio": 1,
        # 引擎侧真实约束
        "leverage": 1.0,        # 全局兜底（所有决策都带逐笔 leverage）
        # 🔴 `notional_lev` 已于 2026-11-02 随引擎移除（策略层现 fail-closed 拒跑）；
        #    本策略一直是 1.0（曝光早就折进 weight）⇒ 直接删键，行为零变化。
        "leverage_brackets": "E:\\A-data\\报告\\元数据\\crypto\\leverage_brackets.json",
        "symbol_filters": "E:\\A-data\\报告\\元数据\\crypto\\symbol_filters.json",
        "liq_trigger": "liqprice",
        "liq_fee_fallback": "exchange_worst",
        "liq_partial": 1,
        "liq_partial_buffer": 0.05,
    },
}

REQUIRES = {"fields": [], "warmup_bars": 0}


def _layer_cte(name, syms, drop, bbw, bbk, hold, sl, arm, trail, start, bar_minutes=5):
    W = "OVER (PARTITION BY ts_code ORDER BY time)"
    WR = "OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN {bw} PRECEDING AND CURRENT ROW)".format(bw=bbw - 1)
    return """
    {n}_base AS (
      SELECT ts_code, time, open, high, low, close, close / lag(close,1) {W} - 1.0 AS r1,
             avg(close) {WR} AS ma_bb,
             stddev_samp(close) {WR} AS sd_bb
      FROM bars WHERE ts_code IN ({syms})
    ), {n}_s AS (
      SELECT *, lead(open,1) {W} AS entry_px, time AS entry_time,
             time + INTERVAL '{hold_m} minutes' AS exit_max_time
      FROM {n}_base
    ), {n}_cand AS (
      SELECT ts_code, entry_time AS trig_time, entry_px, exit_max_time, r1 AS drop_r
      FROM {n}_s
      WHERE r1 <= -{drop} AND (sd_bb > 0 AND close <= ma_bb - {bbk} * sd_bb)
        AND entry_px IS NOT NULL AND exit_max_time IS NOT NULL
        AND entry_time >= TIMESTAMP '{start}'
    ), {n}_scan AS (
      SELECT ck.ts_code, ck.trig_time, ck.entry_px, ck.drop_r, ck.exit_max_time, bb.time AS bar_time,
             (bb.low <= ck.entry_px * (1 - {sl})) AS hit_sl,
             (max(bb.high) OVER (PARTITION BY ck.ts_code, ck.trig_time ORDER BY bb.time
                 ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) >= ck.entry_px * (1 + {arm})
              AND bb.close < max(bb.high) OVER (PARTITION BY ck.ts_code, ck.trig_time ORDER BY bb.time
                 ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) * (1 - {trail})) AS hit_tr
      FROM {n}_cand ck
      JOIN bars bb ON bb.ts_code = ck.ts_code AND bb.time > ck.trig_time AND bb.time <= ck.exit_max_time
    ), {n}_agg AS (
      SELECT ts_code, trig_time, entry_px, drop_r, exit_max_time,
             min(CASE WHEN hit_sl THEN bar_time END) AS t_sl,
             min(CASE WHEN hit_tr THEN bar_time END) AS t_tr
      FROM {n}_scan GROUP BY 1,2,3,4,5
    ), {n}_solved AS (
      SELECT ts_code, trig_time, entry_px, drop_r,
             coalesce(least(coalesce(t_sl, exit_max_time), coalesce(t_tr, exit_max_time)), exit_max_time) AS ex_time
      FROM {n}_agg
    )""".format(n=name, W=W, WR=WR, bw=bbw - 1, hold=hold, hold_m=hold * bar_minutes, sl=sl, arm=arm, trail=trail,
                drop=drop, bbk=bbk, start=start,
                syms=",".join("'%s'" % s for s in syms))


def _cap_cte(name, cap, syms):
    """层并发封顶 + 逐标的不重叠 —— **一次递归扫描，只有被接受的事件才推进状态**。

    🔴 2026-12-06 修正（Leader 签，见 `.agents/docs/history/域演进与审查记录.md`）：
    原实现把「逐标的不重叠」(`_walk`) 跑在封顶 (`_cap_cte`) **之前**，并用**所有候选**
    （含随后被 cap 丢弃的）推进 `last_exit` ⇒ 一个**从未开仓**的事件会挡住同标的的下一笔，
    与下一行 docstring 自己写的「只依赖**已发生**的出场」自相矛盾。
    引擎（`intraday.select_entries`）只按**真正接受**的事件挡单，2026-12-04 ATOM/CRV 的 4 条差异即此。

    现在：按 `(trig_time, ts_code)` 顺序扫；**接受**条件 = 该标的上一笔**已接受**事件已出场
    且 层内未平 < cap；接受才更新 `last_exit` 与未平表 —— 与引擎逐条等价。

    状态：`last_exit` = 按 `syms` 顺序的一维秒表；`open_exits` = 层内已接受、尚未出场的出场秒。
    """
    zeros = ",".join("0.0" for _ in syms)
    symlist = ",".join("'%s'" % s for s in syms)
    cond = ("({n}_ok)")
    return """, {n}_tag AS (
      SELECT *, row_number() OVER (ORDER BY trig_time, ts_code) AS grn,
             list_position([{symlist}], ts_code) AS sym_idx
      FROM {n}_solved
    ), {n}_cw AS (
      WITH RECURSIVE cw(grn, last_exit, open_exits, accepted) AS (
        SELECT CAST(0 AS BIGINT), CAST([{zeros}] AS DOUBLE[]), CAST([] AS DOUBLE[]), FALSE
        UNION ALL
        SELECT t.grn,
               CASE WHEN {ok}
                    THEN list_concat(list_slice(cw.last_exit, 1, coalesce(t.sym_idx, 1) - 1),
                                     [epoch(t.ex_time)],
                                     list_slice(cw.last_exit, coalesce(t.sym_idx, 1) + 1,
                                                len(cw.last_exit)))
                    ELSE cw.last_exit END,
               CASE WHEN {ok}
                    THEN list_append(list_filter(cw.open_exits, x -> x > epoch(t.trig_time)),
                                     epoch(t.ex_time))
                    ELSE list_filter(cw.open_exits, x -> x > epoch(t.trig_time)) END,
               {ok}
        FROM cw JOIN {n}_tag t ON t.grn = cw.grn + 1
      )
      SELECT grn FROM cw WHERE accepted
    ), {n}_kept AS (
      SELECT t.ts_code, t.trig_time, t.entry_px, t.drop_r, t.ex_time
      FROM {n}_tag t JOIN {n}_cw c ON c.grn = t.grn
    )""".format(
        n=name, cap=cap, zeros=zeros, symlist=symlist,
        ok=("t.sym_idx IS NOT NULL"
            " AND list_extract(cw.last_exit, coalesce(t.sym_idx, 1)) < epoch(t.trig_time)"
            f" AND len(list_filter(cw.open_exits, x -> x > epoch(t.trig_time))) < {cap}"))


def _sql(p):
    start = str(p["trade_start"])
    maj = str(p["majors"])
    parts = ["WITH RECURSIVE"]
    maj_list = [s.strip() for s in maj.split(",")]
    allsym = [s.strip() for s in CONFIG["universe"][0].split(":", 1)[1].split(",")]
    alt_list = [s for s in allsym if s not in set(maj_list)]
    parts.append(_layer_cte("maj", maj_list, float(p["majors_drop_thr"]), int(p["majors_bb_w"]), float(p["majors_bb_k"]),
                            int(p["majors_hold_bars"]), float(p["majors_sl"]), float(p["majors_arm"]),
                            float(p["majors_trail"]), start))
    parts.append(",")
    parts.append(_layer_cte("alt", alt_list, float(p["alts_drop_thr"]), int(p["alts_bb_w"]), float(p["alts_bb_k"]),
                            int(p["alts_hold_bars"]), float(p["alts_sl"]), float(p["alts_arm"]),
                            float(p["alts_trail"]), start))
    parts.append(_cap_cte("maj", int(p["majors_cap"]), maj_list))
    parts.append(_cap_cte("alt", int(p["alts_cap"]), alt_list))
    parts.append("""
    , ev AS (
      SELECT ts_code, trig_time, entry_px, drop_r, ex_time, CAST(%(wm)s AS DOUBLE) AS wcol,
             CAST(%(lm)s AS DOUBLE) AS lcol FROM maj_kept
      UNION ALL
      SELECT ts_code, trig_time, entry_px, drop_r, ex_time, CAST(%(wa)s AS DOUBLE) AS wcol,
             CAST(%(la)s AS DOUBLE) AS lcol FROM alt_kept
    )
    SELECT ts_code, trig_time AS time, CAST(1 AS INTEGER) AS signal,
           wcol AS weight,
           CAST(CASE WHEN %(dp)d = 1 THEN drop_r ELSE 0 END AS DOUBLE) AS prio,
           lcol AS leverage
    FROM ev
    UNION ALL
    SELECT ts_code, ex_time AS time, CAST(0 AS INTEGER) AS signal, CAST(NULL AS DOUBLE), CAST(NULL AS DOUBLE),
           CAST(NULL AS DOUBLE) FROM ev
    UNION ALL
    SELECT ts_code, min(time) AS time, CAST(0 AS INTEGER) AS signal, CAST(NULL AS DOUBLE), CAST(NULL AS DOUBLE),
           CAST(NULL AS DOUBLE)
    FROM bars GROUP BY ts_code
    ORDER BY ts_code, time
    """ % dict(wm=float(p["majors_weight"]), wa=float(p["alts_weight"]), dp=int(p.get("depth_prio", 1)),
               lm=float(p.get("majors_lev", 3.0)), la=float(p.get("alts_lev", 2.0))))
    return "".join(parts)


def signals(ctx):
    return ctx.sql_signal(_sql(CONFIG["params"]))