# -*- coding: utf-8 -*-
"""crypto_magic_r1.py — Magic R1：加密三腿合一（5m 主栅格；老板 2026-10-26 定稿并命名）

## 资金口径（老板 2026-10-26）
单账户，预算按 25/75 切分（"两个子账户"只是理解比喻，**不是独立复利**）：
- **布林下轨**：独占 **25%** 保证金预算（持仓长）
- **布林上轨 + 恐慌反转**：共享 **75%**，**先到先得**

## 三条腿都是**原版逻辑**（不做任何简化）
1. 恐慌反转 = `crypto_panic_rev_5m_2layer` **原封不动**（majors/alts 两层 + 单根跌 + 布林 2σ + 递归槽位封顶）
2. 布林上轨 = `crypto_boll_ub_4h_v2`（已通过 4h 原生 vs 5m 桶投影等价性：40 笔 vs 40 笔、+4.82% vs +4.80%）
3. 布林下轨 = `crypto_boll_lb_4h`（已通过等价性：72 笔 vs 74 笔、+38.47% vs +41.55%，槽位不限时）

## 4h → 5m 投影的两条硬规矩（踩过）
① 桶内**不得**用本桶收盘价算的信号（= 前视，单月收益会被放大到 +76%）；
② 信号在**桶末最后一根 5m 的收盘**成立 ⇒ 该根立刻可用（等价于 4h 原生"下一根 4h 开盘成交"）；
   桶内其它 5m 只能用**上一桶**的信号。
"""
CONFIG = {
    "name": "crypto_magic_r2",
    "market": "crypto",
    "desc": "Magic R2 = R1 三腿 + 日线趋势腿（第四条）：趋势腿吃单边趋势，与三条反转腿共享 10 槽",
    "bars": "crypto:5m",
    "freq": "5min",
    "period": ["20240201", "20261023"],
    "funding": "live",
    "universe": ["crypto:BTCUSDT,ETHUSDT,SOLUSDT,XRPUSDT,TRBUSDT,DOGEUSDT,BCHUSDT,LINKUSDT,AVAXUSDT,LTCUSDT,BNBUSDT,OPUSDT,ADAUSDT,1000SHIBUSDT,INJUSDT,FILUSDT,APEUSDT,DOTUSDT,APTUSDT,RUNEUSDT,DYDXUSDT,COMPUSDT,GALAUSDT,ETCUSDT,CRVUSDT,NEARUSDT,ATOMUSDT,1000LUNCUSDT,XLMUSDT,GMTUSDT,LPTUSDT,MASKUSDT,OGNUSDT,UNIUSDT,AXSUSDT,AAVEUSDT,SANDUSDT,LDOUSDT,SNXUSDT,SUSHIUSDT"],
    "params": {
        "trade_start": "2024-02-01", "bars_warmup_bars": 600,
        "max_positions": 10, "leverage": 2.0,
        # ==== 布林两腿（4h 参数，投影到 5m）====
        "band_w": 20, "band_k": 2.0,
        "ub_thr": 0.95, "ub_hold": 4, "ub_exit_ma20": 1, "ub_w": 0.15,
        "volx": 3.0, "br_thr": 0.2,
        "lb_thr": 1.05, "lb_w": 0.125,
        # ==== 恐慌腿（原版 crypto_panic_rev_5m_2layer 全参数）====
        "majors": "BTCUSDT,ETHUSDT,SOLUSDT,BNBUSDT,XRPUSDT,BCHUSDT",
        "majors_drop_thr": 0.015, "majors_bb_w": 120, "majors_bb_k": 2.0,
        "majors_hold_bars": 12, "majors_sl": 0.03, "majors_arm": 0.02, "majors_trail": 0.015,
        "majors_lev": 5.0, "majors_weight": 0.20, "majors_cap": 1,
        "alts_drop_thr": 0.02, "alts_bb_w": 120, "alts_bb_k": 2.0,
        "alts_hold_bars": 12, "alts_sl": 0.02, "alts_arm": 0.02, "alts_trail": 0.015,
        "alts_lev": 3.0, "alts_weight": 0.10, "alts_cap": 2,
        "panic_en": 1, "ub_en": 1, "lb_en": 1,
        # ===== 【R2 新增】第四条腿：日线趋势（R1 没有的能力）=====
        # 为什么补它：R1 三条腿全是"跌了买/涨了追"，吃不到单边趋势；日线动量腿整段持有。
        # 实测（本仓 2026-10-31）：日线 20 只 TSMOM 夏普 1.380 / alpha +40.9%。
        # 实现：日线信号在 5m 栅格上**每天只用前一日收盘算出的值**（无前视），换手天然低。
        "tr_en": 1,        # 1=启用趋势腿
        "tr_thr": 0.6,     # |score| 门槛：5 窗口里至少 4 个同向（score = 符号投票均值）
        "tr_w": 0.08,      # 每笔目标名义/权益
        "tr_long_only": 1, # 1=只做多（与 R1 三条腿同向；0=多空对称）
        "tr_prio": 0.5,    # 槽位排序优先级（R1 上轨 prio≈0.95、下轨≈-1.05、恐慌≈-drop）
    },
}

REQUIRES = {"fields": [], "warmup_bars": 0}

# 主栅格（分钟）—— 与 CONFIG["bars"]="crypto:5m" 一致，供「4h 桶末根」推断用（别写死 3h55m）
BAR_MINUTES = 5


def _layer_cte(name, syms, drop, bbw, bbk, hold, sl, arm, trail, start, bar_minutes=BAR_MINUTES):
    """原版 crypto_panic_rev_5m_2layer::_layer_cte —— 逐字复制，不改口径"""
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
    )""".format(n=name, W=W, WR=WR, bw=bbw - 1, hold=hold, hold_m=hold * bar_minutes, sl=sl, arm=arm, trail=trail,
                drop=drop, bbk=bbk, start=start,
                syms=",".join("'%s'" % s for s in syms))


def _cap_cte(name, cap):
    """原版 _cap_cte —— 并发封顶（只依赖已发生的出场，无前视），逐字复制"""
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
      SELECT t.ts_code, t.trig_time, t.entry_px, t.drop_r, t.ex_time
      FROM {n}_tag t JOIN {n}_cap c ON c.rn = t.grn
    )""".format(n=name, cap=cap)


def _panic_sql(p):
    """恐慌腿（原版装配）—— 返回 WITH RECURSIVE 之后的 CTE 片段 + ev"""
    start = str(p["trade_start"])
    maj_list = [s.strip() for s in str(p["majors"]).split(",")]
    allsym = [s.strip() for s in CONFIG["universe"][0].split(":", 1)[1].split(",")]
    alt_list = [s for s in allsym if s not in set(maj_list)]
    parts = []
    parts.append(_layer_cte("maj", maj_list, float(p["majors_drop_thr"]), int(p["majors_bb_w"]),
                            float(p["majors_bb_k"]), int(p["majors_hold_bars"]), float(p["majors_sl"]),
                            float(p["majors_arm"]), float(p["majors_trail"]), start))
    parts.append(",")
    parts.append(_layer_cte("alt", alt_list, float(p["alts_drop_thr"]), int(p["alts_bb_w"]),
                            float(p["alts_bb_k"]), int(p["alts_hold_bars"]), float(p["alts_sl"]),
                            float(p["alts_arm"]), float(p["alts_trail"]), start))
    parts.append(_cap_cte("maj", int(p["majors_cap"])))
    parts.append(_cap_cte("alt", int(p["alts_cap"])))
    parts.append("""
    , ev AS (
      SELECT ts_code, trig_time, entry_px, drop_r, ex_time, CAST(%(wm)s AS DOUBLE) AS wcol,
             CAST(%(lm)s AS DOUBLE) AS lcol FROM maj_kept
      UNION ALL
      SELECT ts_code, trig_time, entry_px, drop_r, ex_time, CAST(%(wa)s AS DOUBLE) AS wcol,
             CAST(%(la)s AS DOUBLE) AS lcol FROM alt_kept
    ), p_exp AS (   -- 事件展开成逐 5m bar（每笔约 12 根）⇒ 与布林腿的逐 bar held 对齐
      SELECT e.ts_code, g.t AS time, e.wcol, e.lcol, e.drop_r
      FROM ev e, LATERAL generate_series(e.trig_time, e.ex_time - INTERVAL '5 minutes', INTERVAL '5 minutes') AS g(t)
    ), p_bar AS (
      SELECT ts_code, time, max(wcol) AS w_p, max(lcol) AS lev_p, max(drop_r) AS drop_x, 1 AS held_p
      FROM p_exp GROUP BY 1,2
    )""" % dict(wm=float(p["majors_weight"]), wa=float(p["alts_weight"]),
                lm=float(p["majors_lev"]), la=float(p["alts_lev"])))
    return "".join(parts)


def signals(ctx):
    p = CONFIG["params"]
    bw = int(p["band_w"]); bk = float(p["band_k"])
    ub_thr = float(p["ub_thr"]); ub_hold = int(p["ub_hold"]); ub_ma = int(p["ub_exit_ma20"]); ub_w = float(p["ub_w"])
    lb_thr = float(p["lb_thr"]); lb_w = float(p["lb_w"])
    volx = float(p["volx"]); brthr = float(p["br_thr"])
    en_p = int(p["panic_en"]); en_ub = int(p["ub_en"]); en_lb = int(p["lb_en"])
    start = str(p["trade_start"]); lev = float(p["leverage"])
    # 4h 桶的「末根」偏移：4h − 一根 bar（5m ⇒ "235 minutes"）。栅格变了要跟着变，
    # 否则桶尾判定永不成立 ⇒ 该腿永远用上一桶（= 系统性迟一个桶）。
    bend = "%d minutes" % (4 * 60 - int(p.get("bar_minutes", BAR_MINUTES)))

    sql = "WITH RECURSIVE" + _panic_sql(p) + """
    , b5 AS (
      SELECT ts_code, time, open, high, low, close, amount,
             time_bucket(INTERVAL '4 hours', time) AS t4
      FROM bars
    ), dly AS (
      SELECT ts_code, CAST(time AS DATE) AS dd, arg_max(close, time) AS c
      FROM b5 GROUP BY 1, 2
    ), dmom AS (
      SELECT ts_code, dd, c,
             c / NULLIF(lag(c, 15) OVER wd, 0) - 1 AS m15,
             c / NULLIF(lag(c, 20) OVER wd, 0) - 1 AS m20,
             c / NULLIF(lag(c, 25) OVER wd, 0) - 1 AS m25,
             c / NULLIF(lag(c, 30) OVER wd, 0) - 1 AS m30,
             c / NULLIF(lag(c, 35) OVER wd, 0) - 1 AS m35
      FROM dly
      WINDOW wd AS (PARTITION BY ts_code ORDER BY dd)
    ), dsig AS (
      SELECT ts_code, dd,
             (sign(m15) + sign(m20) + sign(m25) + sign(m30) + sign(m35)) / 5.0 AS sc
      FROM dmom
      WHERE m35 IS NOT NULL
    ), b4 AS (
      SELECT ts_code, t4, arg_min(open, time) AS o4, max(high) AS h4, min(low) AS l4,
             arg_max(close, time) AS c4, max(time) AS t4_end, sum(amount) AS amt4
      FROM b5 GROUP BY ts_code, t4
    ), m4 AS (
      SELECT *, avg(c4) OVER wb4 AS ma4, stddev_samp(c4) OVER wb4 AS sd4,
             avg(c4) OVER w50b AS ma50b, avg(amt4) OVER w60b AS amt60b
      FROM b4
      WINDOW wb4  AS (PARTITION BY ts_code ORDER BY t4 ROWS BETWEEN {bwm1} PRECEDING AND CURRENT ROW),
             w50b AS (PARTITION BY ts_code ORDER BY t4 ROWS BETWEEN 49 PRECEDING AND CURRENT ROW),
             w60b AS (PARTITION BY ts_code ORDER BY t4 ROWS BETWEEN 59 PRECEDING AND CURRENT ROW)
    ), m4b AS (
      SELECT *, avg(CASE WHEN ma50b IS NOT NULL AND c4 > ma50b THEN 1.0 ELSE 0.0 END)
                   OVER (PARTITION BY t4) AS breadth4
      FROM m4
    ), s4 AS (
      SELECT *,
             CASE WHEN {enub} = 1 AND ma4 IS NOT NULL AND sd4 IS NOT NULL AND c4 > 0
                   AND (ma4 + {bk} * sd4) / c4 <= {ub_thr}
                   AND ({volx} <= 0 OR amt60b IS NULL OR amt4 >= {volx} * amt60b)
                   AND ({brthr} <= 0 OR (breadth4 IS NOT NULL AND breadth4 >= {brthr}))
                 THEN 1 ELSE 0 END AS trig_up,
             CASE WHEN {enlb} = 1 AND ma4 IS NOT NULL AND sd4 IS NOT NULL AND c4 > 0
                   AND (ma4 - {bk} * sd4) / c4 >= {lb_thr} THEN 1 ELSE 0 END AS trig_dn,
             row_number() OVER (PARTITION BY ts_code ORDER BY t4) AS rn4
      FROM m4b
    ), e4 AS (
      SELECT *, CASE WHEN trig_up = 1 AND coalesce(lag(trig_up) OVER w4, 0) = 0 THEN 1 ELSE 0 END AS en_up
      FROM s4
      WINDOW w4 AS (PARTITION BY ts_code ORDER BY t4)
    ), st4 AS (
      SELECT *, max(CASE WHEN en_up = 1 THEN rn4 END) OVER wr4 AS up_rn,
             max(CASE WHEN en_up = 1 THEN t4 END) OVER wr4 AS up_t
      FROM e4
      WINDOW wr4 AS (PARTITION BY ts_code ORDER BY t4 ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
    ), dnl AS (
      SELECT *, max(CASE WHEN trig_dn = 1 THEN t4 END) OVER wr4b AS dn_trig_t,
             max(CASE WHEN ma4 IS NOT NULL AND c4 >= ma4 THEN t4 END) OVER wr4b AS dn_back_t
      FROM st4
      WINDOW wr4b AS (PARTITION BY ts_code ORDER BY t4 ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
    ), ex4 AS (
      SELECT *, CASE WHEN up_rn IS NOT NULL AND rn4 > up_rn
                   AND (   ({ubma} = 1 AND ma4 IS NOT NULL AND c4 < ma4)
                        OR ({ubhold} > 0 AND (rn4 - up_rn) >= {ubhold}) )
                  THEN t4 END AS up_exit_t
      FROM dnl
    ), l4 AS (
      SELECT *, max(up_exit_t) OVER wp4 AS up_exit
      FROM ex4
      WINDOW wp4 AS (PARTITION BY ts_code ORDER BY t4 ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING)
    ), leg4 AS (
      SELECT ts_code, t4, t4_end,
             CASE WHEN up_t IS NOT NULL AND t4 >= up_t AND (up_exit IS NULL OR up_t > up_exit) THEN 1 ELSE 0 END AS held_up,
             CASE WHEN dn_trig_t IS NOT NULL AND (dn_back_t IS NULL OR dn_trig_t > dn_back_t) THEN 1 ELSE 0 END AS held_dn,
             CASE WHEN up_t IS NOT NULL AND t4 >= up_t AND (up_exit IS NULL OR up_t > up_exit)
                  THEN (ma4 + {bk} * sd4) / NULLIF(c4, 0) ELSE 9 END AS prio_up,
             CASE WHEN dn_trig_t IS NOT NULL AND (dn_back_t IS NULL OR dn_trig_t > dn_back_t)
                  THEN -(ma4 - {bk} * sd4) / NULLIF(c4, 0) ELSE 9 END AS prio_dn
      FROM l4
    ), j AS (
      SELECT s.ts_code, s.time,
             coalesce(pb.held_p, 0) AS held_p,
             coalesce(pb.w_p, 0) AS w_p,
             coalesce(pb.lev_p, {lev}) AS lev_p,
             coalesce(pb.drop_x, 0) AS drop_x,
             coalesce(dt.sc, 0) AS tr_sc,
             -- 🔴 DEF-20261027-11：桶必须**完整**才可用本桶信号。数据截断在桶中间时
             -- t4_end 只是"当前最后一根"，用它算信号 = 前视（实盘每轮只看到截至现在；
             -- 截断测试实测：`s.time = g.t4_end` 会让布林腿在桶中间提前出信号，50 处不一致）。
             -- 完整桶末根 = t4 + (4h − 一根 bar)；`{bend}` 由栅格 BAR_MINUTES 算出（5m ⇒ 235 分钟）。
             -- 判据：`工作区/缺陷清零_20261027/parity/parity_boll_trunc.py`（布林腿不一致 = 0）。
             CASE WHEN s.time = g.t4_end AND g.t4_end >= g.t4 + INTERVAL '{bend}'
                  THEN g.held_up ELSE gp.held_up END AS held_up,
             CASE WHEN s.time = g.t4_end AND g.t4_end >= g.t4 + INTERVAL '{bend}'
                  THEN g.held_dn ELSE gp.held_dn END AS held_dn,
             CASE WHEN s.time = g.t4_end AND g.t4_end >= g.t4 + INTERVAL '{bend}'
                  THEN g.prio_up ELSE gp.prio_up END AS prio_up,
             CASE WHEN s.time = g.t4_end AND g.t4_end >= g.t4 + INTERVAL '{bend}'
                  THEN g.prio_dn ELSE gp.prio_dn END AS prio_dn
      FROM b5 s
      LEFT JOIN p_bar pb ON pb.ts_code = s.ts_code AND pb.time = s.time
      LEFT JOIN leg4 g  ON g.ts_code  = s.ts_code AND g.t4  = s.t4
      LEFT JOIN leg4 gp ON gp.ts_code = s.ts_code AND gp.t4 = s.t4 - INTERVAL '4 hours'
      LEFT JOIN dsig dt ON dt.ts_code = s.ts_code AND dt.dd = CAST(s.time AS DATE) - 1
    ), kk AS (
      SELECT * FROM j WHERE time >= TIMESTAMP '{start}'
    ), sg AS (
      SELECT *,
             CASE WHEN held_p = 0 AND held_up = 0 AND held_dn = 0
                       AND {tr_en} = 1 AND ({tr_lo} = 0 OR tr_sc > 0) AND abs(tr_sc) >= {tr_thr}
                  THEN 1
                  WHEN held_p = 1 OR held_up = 1 OR held_dn = 1 THEN 1 ELSE 0 END AS sig,
             CASE WHEN held_p = 1 THEN w_p
                  WHEN held_up = 1 THEN {ub_w}
                  WHEN held_dn = 1 THEN {lb_w}
                  WHEN held_p = 0 AND held_up = 0 AND held_dn = 0
                       AND {tr_en} = 1 AND ({tr_lo} = 0 OR tr_sc > 0) AND abs(tr_sc) >= {tr_thr}
                  THEN {tr_w}
                  ELSE 0 END AS w_tgt,
             CASE WHEN held_p = 1 THEN -coalesce(drop_x, 0)
                  WHEN held_up = 1 THEN prio_up
                  WHEN held_dn = 1 THEN prio_dn
                  WHEN held_p = 0 AND held_up = 0 AND held_dn = 0
                       AND {tr_en} = 1 AND ({tr_lo} = 0 OR tr_sc > 0) AND abs(tr_sc) >= {tr_thr}
                  THEN {tr_prio}
                  ELSE 9 END AS prio
      FROM kk
    ), sg2 AS (
      SELECT *, CASE WHEN sig = 1 AND coalesce(lag(sig) OVER (PARTITION BY ts_code ORDER BY time), 0) = 0
                     THEN w_tgt ELSE 0.000001 END AS weight_out,
             CASE WHEN sig = 1 AND coalesce(lag(sig) OVER (PARTITION BY ts_code ORDER BY time), 0) = 0
                  THEN CASE WHEN held_p = 1 THEN lev_p ELSE {lev} END ELSE {lev} END AS lev_out
      FROM sg
    )
    SELECT ts_code, time, sig AS signal, weight_out AS weight,
           prio, lev_out AS leverage
    FROM sg2
    ORDER BY time, ts_code
    """.format(bwm1=bw-1, bk=bk, ub_thr=ub_thr, lb_thr=lb_thr, ubma=ub_ma, ubhold=ub_hold,
               ub_w=ub_w, lb_w=lb_w, volx=volx, brthr=brthr,
               enub=en_ub, enlb=en_lb, start=start, lev=lev, bend=bend,
               tr_en=int(p["tr_en"]), tr_thr=float(p["tr_thr"]), tr_w=float(p["tr_w"]),
               tr_lo=int(p["tr_long_only"]), tr_prio=float(p["tr_prio"]))
    return ctx.sql_signal(sql)
