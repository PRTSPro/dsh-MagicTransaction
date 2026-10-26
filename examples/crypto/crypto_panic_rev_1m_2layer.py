# -*- coding: utf-8 -*-
r"""crypto_panic_rev_1m_2layer.py — 加密永续 1m「恐慌反转」· 两层 + 分层杠杆（**1m 专属版**）

## ★ 结论（2026-10-25 研究定稿，**先读这一段**）

**这一版在 2024-02~2026-10 的全窗上跑不赢 5m 版，按老板的三条合格线不合格 ⇒ 不注册、不上操作单。**
（六段拼净值：收益 **+31.66%** / 年化 +10.62% / 夏普 **0.566** / MDD **−71.28%** / alpha 对同池等权 +37.07%；
三条线 = 夏普 ❌、MDD ❌、alpha ✅。对照：5m 版同窗 +702.03% / 夏普 1.945 / MDD −32.74%。）

它有价值的地方不是收益，而是**三条可复用的结论**（证据与逐段数字见 `报告_1m版_20261025.md`）：
1. **1m 化把 5m 版的「成交价美化」揭穿了**：同一条止损规则（破位 ⇒ 下一根开盘成交）在 5m 上最多晚 5 分钟、
   在 1m 上晚 1 分钟 ⇒ 全窗 **+702% → +307%**、MDD −32.7% → −41.8%。**5m 网格的读数对止损成交价是高估的。**
2. **1m 恐慌事件必须「极端 + 持续」两条同时成立**：单根阈值放松（1.0%→0.6%）或去掉回落窗口，
   全窗从 +91.7%（seg0）掉到 −29%~−49% ⇒ 不是"更多事件=更多机会"，是"更多噪声=更多手续费"。
3. **山寨层的 1m 入场跳空是硬成本**：阈值越松跳空越大（−0.6% 事件 **8.8bp**、−1.0% **17.1bp**、−1.6% **2.2bp**）
   ⇒ 松阈值在 1m 上结构性不可做（跳空 17bp + 往返费 17bp ≈ 半个 edge）。

**为什么停在第一轮**：事件/入场/出场三处都按 1m 尺度重写并扫参后，seg0（2024-02~07）+91.7%/夏普 3.67，
但 **seg2/seg3 崩到 −22.4%/−38.3%（MDD 51.8%/62.3%）** ⇒ 参数脊线极窄、不稳健。
再往下调就是"在 166 天上继续拟合"，与老板的"要超额"判据方向相反，故停手。

## 它和 5m 版的关系
5m 版的内核：**单根 K 线暴跌（主流 -1.5% / 山寨 -2%）+ 跌破 BB(120,2σ) ⇒ 抄底 ⇒
-3%/-2% 止损、+2% 后回撤 1.5% 移动止盈、超时 60 分钟**。
本文件不是它的参数搬运，而是把内核按 **1m 的信息与波动尺度重写**：

| 环节 | 5m 版 | 1m 专属版 | 为什么 |
|:--|:--|:--|:--|
| 恐慌定义 | 单根 5m 跌 1.5%/2% | 单根 **1m** 跌 thr +（可选）**5 分钟窗口**也跌破 r5_thr | 1m 的 2% ≈ 5m 的 2% 的 2.2 倍标准差稀有度；实测 1m -1% 事件的前瞻收益与 5m -2% 事件几乎同形 |
| 超卖过滤 | BB(120 根 5m = 10h) | BB(bb_w 根 **1m**) | 窗口单位换成 1m 后必须重设（缺省 600 = 10h，与 5m 版同时间跨度） |
| 入场 | 下一根 5m 开盘（= 恐慌 bar 收盘那一瞬） | 下一根 **1m** 开盘，或**等 N 根连续阳 1m** 再进（confirm_bars） | 1m 才有"卖压是否衰竭"这一格信息；实测**更早进场**（逐分钟提前）有害，故给人一个"更晚/确认后"的旋钮 |
| 止损 | 5m 的 low 破位 ⇒ 下一根 5m 开盘成交（**最多晚 5 分钟**） | 1m 的 low（或 **close**）破位 ⇒ 下一根 1m 开盘成交（最多晚 1 分钟） | 5m 那个"晚 5 分钟成交"会把止损价美化；1m 把这条规则**如实执行** |
| 止盈 | +2% 后回撤 1.5% 移动止盈 | 可选**固定目标 tp** / 移动止盈 arm+trail / 超时 hold_min | 事件后 15 分钟的中位反弹幅度是 1m 才看得见的量级，固定目标更贴合 |
| 分层与资金 | 主流 5x/weight1.00/cap2、山寨 3x/0.45/cap4 | 同（口径不变，便于与 5m 版同池同成本对照） | 换频率不该顺手改资金结构 |

## 必须承认的三件事（写进台账，别只看收益）
1. **1m 化不是免费午餐**：把止损从"晚 5 分钟成交"改成"晚 1 分钟成交"后，同一套参数
   在段 0（2024-02 ~ 2024-07）从 +135.4% / MDD 20.4%（5m 版）掉到 +110.3% / MDD 29.3%
   （严格移植版）—— 5m 版的高读数里有一部分是**成交价美化**，不是 alpha。
2. **样本**：池内 528 只 1m 标的全部更新到 2026-10，零只退市 ⇒ 幸存者偏差不可修，本文数字都是上界。
3. **成本敏感**：每笔往返约 17bp（5bp taker + 5bp 滑点 进，2bp maker + 5bp 滑点 出）× 名义。
   1m 事件密度是 5m 的数倍，**手续费会先吃掉优点**，所以本文件把"事件密度×单笔毛利"当第一约束。
"""
CONFIG = {
    "name": "crypto_panic_rev_1m_2layer",
    "market": "crypto",
    "freq": "1min",
    "bars": "crypto:1m",
    "universe": ["crypto:BTCUSDT,ETHUSDT,SOLUSDT,XRPUSDT,TRBUSDT,DOGEUSDT,BCHUSDT,LINKUSDT,AVAXUSDT,LTCUSDT,BNBUSDT,OPUSDT,ADAUSDT,1000SHIBUSDT,INJUSDT,FILUSDT,APEUSDT,DOTUSDT,APTUSDT,RUNEUSDT,DYDXUSDT,COMPUSDT,GALAUSDT,ETCUSDT,CRVUSDT,NEARUSDT,ATOMUSDT,1000LUNCUSDT,XLMUSDT,GMTUSDT,LPTUSDT,MASKUSDT,OGNUSDT,UNIUSDT,AXSUSDT,AAVEUSDT,SANDUSDT,LDOUSDT,SNXUSDT,SUSHIUSDT"],
    "period": ["20240201", "20261023"],
    "funding": "live",
    "params": {
        "trade_start": "2024-02-01",
        # 预热前伸（根）：1m 的 BB 最长窗见 bb_w；放在 params 才能被 --params 覆盖（顶层优先）
        "bars_warmup_bars": 1200,
        "majors": "BTCUSDT,ETHUSDT,SOLUSDT,BNBUSDT,XRPUSDT,BCHUSDT",
        # ---- 事件网格（两层共用）----
        "grid_min": 5,               # 5 = 事件在 5 分钟边界判（1m 数据/1m 成交/1m 出场）；1 = 逐分钟
        "ev_bars": 1,                # 主窗口 = ev_bars * grid_min 分钟
        # ---- 1m 专属旋钮 ----
        "entry_confirm_bars": 0,     # 0 = 不确认；K = 需要 K 根连续阳 1m 才进场
        "entry_abandon_min": 15,     # 等确认的最长分钟数，超时放弃
        "majors_r15_thr": 0.0,       # 15 分钟窗跌幅（0=不需要；EV5 多尺度共振用）
        "majors_r60_thr": 0.0,       # 60 分钟窗跌幅
        "alts_r15_thr": 0.0,
        "alts_r60_thr": 0.0,
        "vol_size": 1,            # 1 = 权重按 1/相对波动率 缩放（clamp vol_lo~vol_hi）——夏普的主要来源
        "vol_ref": 0.004,         # 参考相对波动率（sd_bb/close）
        "vol_lo": 0.5, "vol_hi": 2.0,
        "majors_ff_bar": 0,          # >0 = 持有到第 K 根仍亏就走（"输家不给时间"）
        "alts_ff_bar": 0,
        "majors_rpos_min": 0.0,      # 当根收盘在 bar 区间的位置 ≥x（0=不开；0.3=上半区，承接信号）
        "majors_green_only": 0,      # 1 = 当根必须收绿（=恐慌已停手才进场）
        "alts_rpos_min": 0.0,
        "alts_green_only": 0,
        "majors_sl_on": "low",       # low = 影线破位；close = 收盘破位（去 1m 影线噪声）
        "alts_sl_on": "low",
        "majors_trail_basis": "high",
        "alts_trail_basis": "high",
        # ---- 非山寨层（资本 40%）----
        "majors_drop_thr": 0.015,    # 单根 5m 跌幅（事件尺度）
        "majors_r5_thr": 0.018,      # 长窗跌幅（5m 单根之外再加一道"持续下跌"确认）
        "majors_r5_min": 10,         # 上面那个窗口的长度（分钟）
        "majors_bb_w": 120, "majors_bb_k": 2.0,
        "majors_hold_min": 60,
        "majors_sl": 0.12, "majors_tp": 0.0, "majors_arm": 0.0, "majors_trail": 0.006,
        "majors_lev": 2.205, "majors_weight": 0.882, "majors_cap": 2,   # 保证金 80/20 往主流倾斜后再等比放大
        # ---- 山寨层（资本 60%）----
        "alts_drop_thr": 0.020,
        "alts_r5_thr": 0.025,
        "alts_r5_min": 10,
        "alts_bb_w": 120, "alts_bb_k": 2.0,
        "alts_hold_min": 60,
        "alts_sl": 0.12, "alts_tp": 0.0, "alts_arm": 0.0, "alts_trail": 0.006,
        "alts_lev": 2.205, "alts_weight": 0.1103, "alts_cap": 4,
        "exit_mode": "asym", "max_positions": 6, "depth_prio": 1,
        # 引擎侧真实约束
        "leverage": 1.0, "notional_lev": 1.0,
        "leverage_brackets": "E:\\A-data\\报告\\元数据\\crypto\\leverage_brackets.json",
        "symbol_filters": "E:\\A-data\\报告\\元数据\\crypto\\symbol_filters.json",
        "liq_trigger": "liqprice", "liq_fee_fallback": "exchange_worst",
        "liq_partial": 1, "liq_partial_buffer": 0.05,
    },
}
REQUIRES = {"fields": [], "warmup_bars": 0}


def _layer_cte(name, syms, drop, r5thr, ev_bars, bbw, bbk, hold_min, sl, tp, arm, trail,
               grid_min, start, confirm_bars, abandon_min, sl_on, trail_basis, r5_min=5,
               rpos_min=0.0, green_only=0, ff_bar=0, r15thr=0.0, r60thr=0.0):
    r15b = max(1, int(round(15.0 / float(grid_min))))
    r60b = max(1, int(round(60.0 / float(grid_min))))
    r15_cond = ("AND (r15 <= -{x})".format(x=float(r15thr)) if float(r15thr) > 0 else "")
    r60_cond = ("AND (r60 <= -{x})".format(x=float(r60thr)) if float(r60thr) > 0 else "")
    # ff_bar>0：持有到第 K 根时若收盘仍在成本下方 ⇒ 立刻出场（"输家不给时间"）
    ff_on = "TRUE" if int(ff_bar) > 0 else "FALSE"
    # r5 的滞后根数 = r5_min / grid_min（网格是 5 分钟边界时滞后 1 根 = 5 分钟）
    r5b = max(1, int(round(float(r5_min) / float(grid_min))))
    W = "OVER (PARTITION BY ts_code ORDER BY time)"
    WR = "OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN {bw} PRECEDING AND CURRENT ROW)".format(bw=bbw - 1)
    grid = "((epoch(CAST(time AS TIMESTAMP)) + 60) % {gm} = 0)".format(gm=60 * int(grid_min))
    sl_col = "bb.close" if str(sl_on).lower() == "close" else "bb.low"
    sl_on_flag = float(sl) > 0
    tr_col = "bb.close" if str(trail_basis).lower() == "close" else "bb.high"
    tp_on = float(tp) > 0
    tr_on = float(arm) > 0 and float(trail) > 0
    r5_cond = ("AND (r5 <= -{x})".format(x=float(r5thr)) if float(r5thr) > 0 else "")
    # 单根跌幅：<=0 视为「不设单根条件」（用于"只要 10 分钟崩过、当根什么样都行"这类事件）
    r1_cond = ("r1 <= -{d}".format(d=float(drop)) if float(drop) > 0 else "TRUE")
    rpos_cond = ("AND (rpos >= {x})".format(x=float(rpos_min)) if float(rpos_min) > 0 else "")
    green_cond = "AND (r1 > 0)" if int(green_only) else ""
    tp_expr = ("(bb.high >= ck.entry_px * (1 + {tp}))".format(tp=float(tp)) if tp_on else "FALSE")
    tr_expr = ("(max({c}) OVER (PARTITION BY ck.ts_code, ck.trig_time ORDER BY bb.time "
               "ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) >= ck.entry_px * (1 + {arm}) "
               "AND bb.close < max({c}) OVER (PARTITION BY ck.ts_code, ck.trig_time ORDER BY bb.time "
               "ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) * (1 - {trail}))").format(c=tr_col, arm=float(arm), trail=float(trail)) if tr_on else "FALSE"

    if int(confirm_bars) <= 0:
        ent = """, {n}_ent AS (
      SELECT ts_code, trig_time AS entry_time, trig_next_open AS entry_px, drop_r, r5 FROM {n}_cand
      WHERE trig_next_open IS NOT NULL
    )""".format(n=name)
    else:
        ent = """, {n}_win AS (
      SELECT c.ts_code, c.trig_time, c.drop_r, c.r5, bb.time AS bar_time,
             lead(bb.open, 1) OVER (PARTITION BY c.ts_code, c.trig_time ORDER BY bb.time) AS nxt_open,
             sum(CASE WHEN bb.close > bb.open THEN 1 ELSE 0 END)
                OVER (PARTITION BY c.ts_code, c.trig_time ORDER BY bb.time
                      ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS n_green
      FROM {n}_cand c
      JOIN bars bb ON bb.ts_code = c.ts_code AND bb.time > c.trig_time
                  AND bb.time <= c.trig_time + INTERVAL {abn} MINUTE
    ), {n}_hit AS (
      SELECT *, row_number() OVER (PARTITION BY ts_code, trig_time ORDER BY bar_time) AS k
      FROM {n}_win WHERE n_green >= {K}
    ), {n}_ent AS (
      SELECT ts_code, bar_time AS entry_time, nxt_open AS entry_px, drop_r, r5
      FROM {n}_hit WHERE k = 1 AND nxt_open IS NOT NULL
    )""".format(n=name, abn=int(abandon_min), K=int(confirm_bars))

    return """
    {n}_base AS (
      SELECT ts_code, time, open, high, low, close, {grid} AS is_grid,
             lead(open, 1) {W} AS next_open
      FROM bars WHERE ts_code IN ({syms})
    ), {n}_grid AS (
      SELECT ts_code, time, close, high, low, next_open,
             (close - low) / nullif(high - low, 0) AS rpos,
             avg(close) {WR} AS ma_bb,
             stddev_samp(close) {WR} AS sd_bb,
             close / lag(close, {evb}) {W} - 1.0 AS r1,
             close / lag(close, {r5b}) {W} - 1.0 AS r5,
             close / lag(close, {r15b}) {W} - 1.0 AS r15,
             close / lag(close, {r60b}) {W} - 1.0 AS r60
      FROM {n}_base WHERE is_grid
    ), {n}_cand AS (
      SELECT ts_code, time AS trig_time, next_open AS trig_next_open, r1 AS drop_r, r5
      FROM {n}_grid
      WHERE {r1c} {r5c} {r15c} {r60c} {rp_c} {gr_c} AND (sd_bb > 0 AND close <= ma_bb - {bbk} * sd_bb)
        AND next_open IS NOT NULL
        AND time >= TIMESTAMP '{start}'
    ){ent}, {n}_plan AS (
      SELECT ts_code, entry_time AS trig_time, entry_px, drop_r,
             entry_time + INTERVAL {hold} MINUTE AS exit_max_time
      FROM {n}_ent
    ), {n}_scan AS (
      SELECT ck.ts_code, ck.trig_time, ck.entry_px, ck.drop_r, ck.exit_max_time, bb.time AS bar_time,
             row_number() OVER (PARTITION BY ck.ts_code, ck.trig_time ORDER BY bb.time) AS kk,
             (bb.close < ck.entry_px) AS close_below,
             ({sl_chk}) AS hit_sl,
             {tp_e} AS hit_tp,
             {tr_e} AS hit_tr
      FROM {n}_plan ck
      JOIN bars bb ON bb.ts_code = ck.ts_code AND bb.time > ck.trig_time AND bb.time <= ck.exit_max_time
    ), {n}_agg AS (
      SELECT ts_code, trig_time, entry_px, drop_r, exit_max_time,
             min(CASE WHEN hit_sl THEN bar_time END) AS t_sl,
             min(CASE WHEN hit_tp THEN bar_time END) AS t_tp,
             min(CASE WHEN hit_tr THEN bar_time END) AS t_tr,
             min(CASE WHEN {ff_on} AND kk = {ff_bar} AND close_below THEN bar_time END) AS t_ff
      FROM {n}_scan GROUP BY 1,2,3,4,5
    ), {n}_solved AS (
      SELECT ts_code, trig_time, entry_px, drop_r,
             least(coalesce(t_sl, exit_max_time), coalesce(t_tp, exit_max_time),
                   coalesce(t_tr, exit_max_time), coalesce(t_ff, exit_max_time)) AS ex_time
      FROM {n}_agg
    ), {n}_numbered AS (
      SELECT *, row_number() OVER (PARTITION BY ts_code ORDER BY trig_time) AS rn FROM {n}_solved
    ), {n}_walk AS (
      SELECT ts_code, rn, trig_time, entry_px, drop_r, ex_time, ex_time AS last_exit, TRUE AS kept
      FROM {n}_numbered WHERE rn = 1
      UNION ALL
      SELECT n.ts_code, n.rn, n.trig_time, n.entry_px, n.drop_r, n.ex_time,
             CASE WHEN n.trig_time > w.last_exit THEN n.ex_time ELSE w.last_exit END,
             (n.trig_time > w.last_exit)
      FROM {n}_walk w JOIN {n}_numbered n ON n.ts_code = w.ts_code AND n.rn = w.rn + 1
    ), {n}_final AS (
      SELECT ts_code, trig_time, entry_px, drop_r, ex_time FROM {n}_walk WHERE kept
    )""".format(n=name, W=W, WR=WR, bw=bbw - 1, hold=int(hold_min), sl=sl, arm=arm, trail=trail,
                drop=drop, bbk=bbk, start=start, grid=grid, evb=int(ev_bars), gm=int(grid_min),
                ent=ent, sl_col=sl_col, sl_chk=((sl_col + " <= ck.entry_px * (1 - %s)" % float(sl)) if sl_on_flag else "FALSE"),
                r5c=r5_cond, tp_e=tp_expr, tr_e=tr_expr, r5b=r5b,
                r1c=r1_cond, rp_c=rpos_cond, gr_c=green_cond, ff_on=ff_on, ff_bar=int(ff_bar) or 1,
                r15c=r15_cond, r60c=r60_cond, r15b=r15b, r60b=r60b,
                syms=",".join("'%s'" % s for s in syms))


def _cap_cte(name, cap):
    return """, {n}_tag AS (
      SELECT *, row_number() OVER (ORDER BY trig_time, ts_code) AS grn FROM {n}_final
    ), {n}_cap AS (
      WITH RECURSIVE cw(rn, open_exits, accepted) AS (
        SELECT CAST(0 AS BIGINT), CAST([] AS DOUBLE[]), FALSE
        UNION ALL
        SELECT t.grn,
               CASE WHEN len(list_filter(cw.open_exits, x -> x > epoch(t.trig_time))) < {cap}
                    THEN list_append(list_filter(cw.open_exits, x -> x > epoch(t.trig_time)), epoch(t.ex_time))
                    ELSE list_filter(cw.open_exits, x -> x > epoch(t.trig_time)) END,
               CASE WHEN len(list_filter(cw.open_exits, x -> x > epoch(t.trig_time))) >= {cap}
                    THEN FALSE ELSE TRUE END
        FROM cw JOIN {n}_tag t ON t.grn = cw.rn + 1
      )
      SELECT rn FROM cw WHERE accepted
    ), {n}_kept AS (
      SELECT t.ts_code, t.trig_time, t.entry_px, t.drop_r, t.ex_time,
             (g.sd_bb / NULLIF(g.close, 0)) AS relsd
      FROM {n}_tag t JOIN {n}_cap c ON c.rn = t.grn
      LEFT JOIN {n}_grid g ON g.ts_code = t.ts_code AND g.time = t.trig_time
    )""".format(n=name, cap=cap)


def _sql(p):
    start = str(p["trade_start"])
    gm = int(p["grid_min"]); evb = int(p["ev_bars"])
    cb = int(p.get("entry_confirm_bars", 0)); abn = int(p.get("entry_abandon_min", 15))
    parts = ["WITH RECURSIVE"]
    maj_list = [s.strip() for s in str(p["majors"]).split(",")]
    allsym = [s.strip() for s in CONFIG["universe"][0].split(":", 1)[1].split(",")]
    alt_list = [s for s in allsym if s not in set(maj_list)]
    parts.append(_layer_cte("maj", maj_list, float(p["majors_drop_thr"]), float(p.get("majors_r5_thr", 0)),
                            evb, int(p["majors_bb_w"]), float(p["majors_bb_k"]), int(p["majors_hold_min"]),
                            float(p["majors_sl"]), float(p.get("majors_tp", 0)),
                            float(p.get("majors_arm", 0)), float(p.get("majors_trail", 0)),
                            gm, start, cb, abn, p.get("majors_sl_on", "low"), p.get("majors_trail_basis", "high"),
                            float(p.get("majors_r5_min", 5)), float(p.get("majors_rpos_min", 0)),
                            int(p.get("majors_green_only", 0)), int(p.get("majors_ff_bar", 0)),
                            float(p.get("majors_r15_thr", 0)), float(p.get("majors_r60_thr", 0))))
    parts.append(",")
    parts.append(_layer_cte("alt", alt_list, float(p["alts_drop_thr"]), float(p.get("alts_r5_thr", 0)),
                            evb, int(p["alts_bb_w"]), float(p["alts_bb_k"]), int(p["alts_hold_min"]),
                            float(p["alts_sl"]), float(p.get("alts_tp", 0)),
                            float(p.get("alts_arm", 0)), float(p.get("alts_trail", 0)),
                            gm, start, cb, abn, p.get("alts_sl_on", "low"), p.get("alts_trail_basis", "high"),
                            float(p.get("alts_r5_min", 5)), float(p.get("alts_rpos_min", 0)),
                            int(p.get("alts_green_only", 0)), int(p.get("alts_ff_bar", 0)),
                            float(p.get("alts_r15_thr", 0)), float(p.get("alts_r60_thr", 0))))
    parts.append(_cap_cte("maj", int(p["majors_cap"])))
    parts.append(_cap_cte("alt", int(p["alts_cap"])))
    parts.append("""
    , ev AS (
      SELECT ts_code, trig_time, entry_px, drop_r, ex_time, CAST(%(wm)s * %(vs_core)s AS DOUBLE) AS wcol,
             CAST(%(lm)s AS DOUBLE) AS lcol FROM maj_kept
      UNION ALL
      SELECT ts_code, trig_time, entry_px, drop_r, ex_time, CAST(%(wa)s * %(vs_core)s AS DOUBLE) AS wcol,
             CAST(%(la)s AS DOUBLE) AS lcol FROM alt_kept
    )
    SELECT ts_code, trig_time AS time, CAST(1 AS INTEGER) AS signal, wcol AS weight,
           CAST(CASE WHEN %(dp)d = 1 THEN drop_r ELSE 0 END AS DOUBLE) AS prio, lcol AS leverage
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
               vs_core=("LEAST({hi}, GREATEST({lo}, {ref} / NULLIF(relsd, 0)))".format(
                   hi=float(p.get("vol_hi", 2.0)), lo=float(p.get("vol_lo", 0.5)), ref=float(p.get("vol_ref", 0.004)))
                   if int(p.get("vol_size", 0)) else "1.0"),
               lm=float(p.get("majors_lev", 5.0)), la=float(p.get("alts_lev", 3.0))))
    return "".join(parts)


def signals(ctx):
    return ctx.sql_signal(_sql(CONFIG["params"]))
