# -*- coding: utf-8 -*-
r"""crypto_magic_r3.py — Magic R3：四腿合一（5m 主栅格；老板 2026-10-31 定方向）

## 与 R1/R1B/R2 的差别（老板 2026-10-31 拍板五条）
1. **腿集 = R1 三腿 + 做空腿**（`crypto_bear_rally_fade_4h`）：下轨 / 上轨 / 恐慌反转
   **信号逻辑一字不改**，新增第四条腿 = 熊市反弹衰竭做空（4h 事件投影到 5m 栅格）。
   **不含**日线趋势腿 —— R2 已实测它是负贡献（夏普 2.144→0.674，填充档也只有 1.378）。
2. **总名义 ≤ 1.0×权益（硬约束）**：实盘 `max_gross_ratio=1.0` 是真金白银的闸，回测必须等效
   —— 否则重演 R1B「回测峰值名义 1.35 / 实盘被 R_GROSS 拒掉第三条腿」的分叉。
   做法 = **压缩各腿尺寸到峰值合计 ≤ 1.0**（见下「预算表」），不抬杠杆、不改实盘风控。
3. **分腿独立槽位**：`max_positions=14` 总闸 + 做空腿自己的事件级 cap `sh_cap=4`
   ⇒ 多头快池**保底 10 槽**（14−4），两腿互不挤占。R2 的失败根因就是槽位饱和
   （10 槽被三条反转腿占满，低频腿只能挤掉优质槽位或稀释权重）。
4. 回测/研究版：做空腿池 = Magic 的 40 只。**这是唯一可行的组合方式** ——
   全池 528 只 × 5m × 2.7 年 ≈ 1.1 亿行，远超 bars 行阀 1500 万 + 内存红线。
   缩池代价已实测（2024-02-01~2026-10-30 同窗 4h 原生）：ALL 夏普 1.7128 / +193.33%，
   40 池 夏普 1.2996 / +87.00% —— 仍稳过 1.00 线。
5. 验收 = **夏普最大化优先**（风险调整最优，允许总收益低于 R1B）。

## 预算表（**定稿参数**；逐腿都是「槽位 × 单笔 weight」）
| 腿 | 槽位 cap | 单笔 weight | 满配名义 | 杠杆 |
|:--|--:|--:|--:|--:|
| 恐慌·主流 | 1（原版） | 0.10 | 0.10 | 2x |
| 恐慌·山寨 | 2（原版） | 0.10 | 0.20 | 2x |
| 布林上轨 | 99（= 不限，靠总闸） | 0.069 | — | 2x |
| 布林下轨 | 99（= 不限，靠总闸） | 0.052 | — | 2x |
| 做空腿 | **6** | 0.052 | 0.312 | 1x / 2x（qv20≥2亿） |
| **总闸 `max_positions`** | **16** | — | 实测峰值 **99.05%**（日末）/ **99.67%**（逐 5m bar） | — |

- **「多头保 10 槽」= 16 − 6**（做空腿满仓时多头仍有 10 槽），做空空仓时多头可用满 16 槽。
- ⚠️ **名义 ≤1.0 是经验值、不是结构保证**：入场最坏组合 = 1.095（含空头）/ 1.197（无空头），
  实盘 `max_gross=1.0` 在极端日仍会拒单（2026-10-31 生产模式验收实测：288,864 个 5m 时点里
  > 1.0 的 = 0，但**只剩 0.5% 余量**）。
- ⚠️ `ub_cap/lb_cap=99` 让 `leg4` 的 `held_up/held_dn` 多挂了 `AND uk.st_t IS NOT NULL`
  ⇒ **调小就会改到 R1 的持有逻辑**（当前非绑定故与 R1 等价，验收已用 260,928 行 0 差异证实）。

## 做空腿的 4h → 5m 投影（与布林腿同一套硬规矩，本仓踩过两次）
- 桶内**不得**用本桶收盘价算的信号（前视）；
- 做空腿状态在**桶末最后一根 5m 的收盘**成立 ⇒ 该根立刻可用，等价于 4h 原生
  「次根 4h 开盘成交」；桶内其它 5m 只能用**上一桶**的状态（`sh_cov_prev`）。
- 出场全部在信号里（不写 manage）：TP 5% / SL 20% / 最长 120 根 4h（20 日），
  收盘触发、次桶开盘执行 —— 投影后「次桶开盘」= 该桶末根的下一根 5m 开盘，逐位等价。

## 一次性的口径差异（必须读，否则数字与原版不可比）
- 做空腿原版用 `frac`（可用现金比例作保证金），R3 用 `weight`（名义/权益）——
  组合里必须用目标权重才能共享预算（`frac` 是逐笔顺序扣减、会几何衰减）。
- 原版 `min_bars=2400 根 4h`（=400 日龄）在 5m 栅格上换成 `age_bars(5m) >= 115200`
  （2400×48；`age_bars` 由装配层从**全库**算，不受预热前伸影响，语义同一）。
"""

CONFIG = {
    "name": "crypto_magic_r3",
    "market": "crypto",
    "desc": ("Magic R3 · 四腿合一（5m 栅格）：R1 三腿（下轨/上轨/恐慌）+ 熊市反弹衰竭做空腿；"
             "总名义≤1.0、分腿独立槽位（总闸 16、做空独立 6 槽 ⇒ 多头最坏仍有 10 槽）"),
    "bars": "crypto:5m",
    "freq": "5min",
    # 🔴 2026-11-01（老板拍板 B，DEF-20261101-04 / DEF-20261031-03）：**回测与实盘对齐到同一目标口径**。
    #    实盘 `magic.py` 一直传 `weight_rebalance=True`；回测此前缺省 false ⇒ 段内不按 weight 调仓
    #    ⇒ 「段内权重调整」类修复无法被回测验证。与 `crypto_magic_r1_b.py`（commit 92d3b4b）同源。
    "weight_rebalance": True,
    "period": ["20240201", "20261030"],
    "funding": "live",
    "universe": ["crypto:BTCUSDT,ETHUSDT,SOLUSDT,XRPUSDT,TRBUSDT,DOGEUSDT,BCHUSDT,LINKUSDT,AVAXUSDT,LTCUSDT,BNBUSDT,OPUSDT,ADAUSDT,1000SHIBUSDT,INJUSDT,FILUSDT,APEUSDT,DOTUSDT,APTUSDT,RUNEUSDT,DYDXUSDT,COMPUSDT,GALAUSDT,ETCUSDT,CRVUSDT,NEARUSDT,ATOMUSDT,1000LUNCUSDT,XLMUSDT,GMTUSDT,LPTUSDT,MASKUSDT,OGNUSDT,UNIUSDT,AXSUSDT,AAVEUSDT,SANDUSDT,LDOUSDT,SNXUSDT,SUSHIUSDT"],
    # `age_bars` = 该标的**库内**已有 bar 数（装配层从全库算，不受预热前伸影响）
    "crypto_columns": ["age_bars"],
    "params": {
        # 🔴 2026-11-01：「每 bar 发权重」+ `weight_rebalance=True` 后**必须**给死区，
        #    否则引擎每根 bar 都按最新权益贴合目标 ⇒ 换手爆炸（实测 tol=0 时成交
        #    35.2 万笔 = 351 笔/天，而实盘风控 `max_orders_per_day=60` ⇒ 回测跑得了、实盘跑不了）。
        #    0.10 = 与 `crypto_trend_daily_v3` 同值（偏离 <10% 权益不动手）。
        "rebalance_tol": 0.005,
        "trade_start": "2024-02-01",
        # 5m 预热：布林腿只要 600 根（50 小时）；做空腿要 300 根 4h = 50 天。
        #
        # 🔴 2026-11-01 性能改写（老板选 A）：原来是**绝对日期** `bars_start: "20231201"` ——
        #    不管回测哪一段都从 2023-12 读起 ⇒ 回测 2026-10 这一个月也要读 **1063 天**数据。
        #    实测代价：R3 179.8s vs R1B 9.1s（同窗口 2026-10），4GB 上限下还会 OOM。
        #    改成**相对前伸** 20000 根（5m）= 69 天 ⇒ 做空腿的 50 天预热绰绰有余，
        #    读多少数据只跟回测窗口有关、不再跟"回测到哪天"有关。
        "bars_warmup_bars": 20000,
        # 注：做空腿的 4h 布林要 300 根 4h（= 50 天），20000 根 5m = 69 天已覆盖，不再另设参数。
        # 总槽位 = 多头快池 10 + 做空 4（做空腿另有自己的事件级 cap=4）
        "max_positions": 14, "leverage": 2.0,
        # ==== 布林两腿（4h 参数，投影到 5m；R1 原逻辑，只改尺寸）====
        "band_w": 20, "band_k": 2.0,
        "ub_thr": 0.95, "ub_hold": 4, "ub_exit_ma20": 1, "ub_w": 0.081, "ub_cap": 99,
        "volx": 3.0, "br_thr": 0.2,
        "lb_thr": 1.05, "lb_w": 0.062, "lb_cap": 99, "lb_max_bars": 240,
        # ==== 恐慌腿（原版 crypto_panic_rev_5m_2layer 全参数；只改 weight / lev）====
        "majors": "BTCUSDT,ETHUSDT,SOLUSDT,BNBUSDT,XRPUSDT,BCHUSDT",
        "majors_drop_thr": 0.015, "majors_bb_w": 120, "majors_bb_k": 2.0,
        "majors_hold_bars": 12, "majors_sl": 0.03, "majors_arm": 0.02, "majors_trail": 0.015,
        "majors_lev": 2.0, "majors_weight": 0.122, "majors_cap": 1,
        "alts_drop_thr": 0.02, "alts_bb_w": 120, "alts_bb_k": 2.0,
        "alts_hold_bars": 12, "alts_sl": 0.02, "alts_arm": 0.02, "alts_trail": 0.015,
        "alts_lev": 2.0, "alts_weight": 0.122, "alts_cap": 2,
        "panic_en": 1, "ub_en": 1, "lb_en": 1,
        # ===== 【R3 新增】第四条腿：熊市反弹衰竭做空（crypto_bear_rally_fade_4h 逻辑）=====
        # 事件：30 根 4h（5 日）涨幅 >= 15% 且收盘 < MA300（50 日线）=> 次根 4h 开盘做空
        # 出场：TP 5% / SL 20% / 最长 120 根 4h（20 日），收盘触发、次根开盘执行
        # 池闸：qv20（20 日均额）>= 1 亿 U + 库内已有 400 天历史（= 原版 min_bars 2400 根 4h）
        "sh_en": 1,
        "sh_rally_win": 30, "sh_rally_ret": 0.15, "sh_trend_ma": 300, "sh_hold_bars": 120,
        "sh_tp": 0.05, "sh_sl": 0.20,
        "sh_min_qv": 100000000.0, "sh_min_age_bars": 115200,
        "sh_w": 0.062, "sh_cap": 4,
        # 杠杆分档：qv20 >= 2 亿 U 用 2x（保证金减半、名义不变），其余 1x（原版定档）
        # ⚠️ "名义不变"在这里 = **杠杆归一**（同策略 1x→2x 时保持每笔名义，读数与 1x 版可比）=
        #    §4.5 的"特定需求"；**不是**研发探索的默认框架（默认顺序 = 保证金 → 杠杆 → 名义，
        #    正本 = `.agents\docs\策略研发方法论.md` §4.5）。
        "sh_lev": 1.0, "sh_lev_hi": 2.0, "sh_lev_hi_qv": 200000000.0,
        # 槽位排序：做空腿**最优先**（prio 最负）—— 它持有 20 天、低频，若被 5m 高频腿
        # 抢完槽就永远开不进去（R2 的同款失败）；多头腿之间保持 R1 的相对次序。
        "sh_prio": -100.0,
        # 🔴 2026-11-20 出场语义声明（老板令「策略声明 / 监控展示 / 策略行为」三处对齐；
        #    正本 = 缺陷单 DEF-20261103-19）。**只是声明，不改任何行为。**
        #    · 本文件是**多腿合一**：每腿各自持有上限（majors_hold_bars=12 / alts_hold_bars=12 /
        #      ub_hold=4 / lb_max_bars=240 / sh_hold_bars=120 根 4h）。
        #    · sh 腿是「span 并集」语义（连续触发时覆盖终点一路后推、signal 恒 -1）⇒
        #      **合并仓位既没有单一持仓上限、也没有单一平仓触发价**。
        #    · 监控只在 `exit_semantics == "span_union"` 时改写话术；这里刻意写 `per_leg`
        #      ⇒ 不把单腿的「单段上限」话术套到合并仓位上。
        #    · 这三个键**不是决策列**、引擎不读、不进 SQL ⇒ 不影响回测读数。
        "exit_semantics": "per_leg",
        "exit_semantics_ref": "DEF-20261103-19",
        "exit_semantics_text": (
            "多腿合一：每腿各自持有上限（majors/alts 12 根 5m、ub 4 根 4h、lb 240 根 5m、"
            "sh 120 根 4h）；sh 腿连续触发按 span 并集叠加 ⇒ 合并仓位无单一持仓上限、"
            "也无单一平仓触发价"
        ),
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


def _short_sql(p):
    """【R3 新增】做空腿：熊市反弹衰竭（crypto_bear_rally_fade_4h 的事件逻辑，投影到 5m）。

    产出两张逐 5m 的状态表供主 SELECT join：
      `sh_cov`      = 本桶状态（**只许**用在完整桶的末根上）
      `sh_cov_prev` = 上一桶状态（桶内其它 5m 只能用这个 ⇒ 无前视）
    列：`sh_held`(1/0) + `sh_lev`（逐笔杠杆，按入场时 qv20 分档）。
    """
    rw = int(p["sh_rally_win"]); thr = float(p["sh_rally_ret"]); ma = int(p["sh_trend_ma"])
    hold = int(p["sh_hold_bars"]); tp = float(p["sh_tp"]); sl = float(p["sh_sl"])
    min_qv = float(p["sh_min_qv"]); min_age = int(p["sh_min_age_bars"])
    cap = int(p["sh_cap"]); lev0 = float(p["sh_lev"])
    lev_hi = float(p["sh_lev_hi"]); lev_hi_qv = float(p["sh_lev_hi_qv"])
    start = str(p["trade_start"])
    return """
    , sh_m4 AS (   -- 4h 指标（全部向后窗口；qv20 按「日均额」口径 × 6 根/日）
      SELECT ts_code, t4, t4_end, o4, c4, amt4, age5,
             row_number() OVER (PARTITION BY ts_code ORDER BY t4) AS srn4,
             avg(c4) OVER (PARTITION BY ts_code ORDER BY t4
                           ROWS BETWEEN {ma_m1} PRECEDING AND CURRENT ROW) AS ma_s,
             c4 / NULLIF(lag(c4, {rw}) OVER (PARTITION BY ts_code ORDER BY t4), 0) - 1.0 AS ret5,
             avg(amt4) OVER (PARTITION BY ts_code ORDER BY t4
                             ROWS BETWEEN {qv_m1} PRECEDING AND CURRENT ROW) * 6.0 AS qv20
      FROM b4
    ), sh_ev AS (  -- 事件：5 日急涨 >=15% 但仍在 MA300(50 日) 之下 + 流动性/年龄两闸
      SELECT ts_code, srn4 AS ev_rn, t4, ret5
      FROM sh_m4
      WHERE ret5 >= {thr} AND ma_s IS NOT NULL AND c4 < ma_s
        AND qv20 >= {min_qv} AND age5 >= {min_age}
        AND t4 >= TIMESTAMP '{start}'
    ), sh_ent AS ( -- 入场价 = 次桶开盘（与引擎 next_open 同源，非前视）
      SELECT e.ts_code, e.ev_rn, e.ret5 AS ev_ret5, n.o4 AS entry_px, n.qv20 AS ent_qv, e.t4, n.t4_end AS ent_end
      FROM sh_ev e JOIN sh_m4 n ON n.ts_code = e.ts_code AND n.srn4 = e.ev_rn + 1
    ), sh_path AS (-- 持有路径（逐 4h 收盘）
      SELECT en.ts_code, en.ev_rn, en.entry_px, p.srn4, p.c4
      FROM sh_ent en JOIN sh_m4 p
        ON p.ts_code = en.ts_code AND p.srn4 BETWEEN en.ev_rn + 1 AND en.ev_rn + {hold}
    ), sh_ex AS (  -- TP/SL：首个满足的 4h 收盘（次桶开盘执行由信号边沿负责）
      SELECT ts_code, ev_rn, min(srn4) AS exit_rn
      FROM sh_path
      WHERE ({tp} > 0 AND c4 <= entry_px * (1.0 - {tp}))
         OR ({sl} > 0 AND c4 >= entry_px * (1.0 + {sl}))
      GROUP BY ts_code, ev_rn
    ), sh_span AS (
      SELECT en.ts_code, en.ev_rn, en.ev_ret5, en.entry_px,
             least(coalesce(x.exit_rn, en.ev_rn + {hold}), en.ev_rn + {hold}) AS end_rn,
             epoch(en.t4) AS ev_s,
             CASE WHEN {lev_hi} > 1.0 AND en.ent_qv >= {lev_hi_qv} THEN {lev_hi} ELSE {lev0} END AS lev_sh
      FROM sh_ent en LEFT JOIN sh_ex x ON x.ts_code = en.ts_code AND x.ev_rn = en.ev_rn
    ), sh_tag AS (
      SELECT s.*, row_number() OVER (ORDER BY s.ev_s, s.ts_code) AS grn FROM sh_span s
    ), sh_capw AS ( -- 分腿独立槽位：做空腿自己的并发上限（不占多头快池的槽）
      WITH RECURSIVE cw(rn, open_exits, accepted) AS (
        SELECT CAST(0 AS BIGINT), CAST([] AS DOUBLE[]), FALSE
        UNION ALL
        SELECT t.grn,
               CASE WHEN len(list_filter(cw.open_exits, x -> x > t.ev_s)) < {cap}
                    THEN list_append(list_filter(cw.open_exits, x -> x > t.ev_s),
                                     t.ev_s + (t.end_rn - t.ev_rn) * 14400.0)
                    ELSE list_filter(cw.open_exits, x -> x > t.ev_s) END,
               CASE WHEN len(list_filter(cw.open_exits, x -> x > t.ev_s)) >= {cap}
                    THEN FALSE ELSE TRUE END
        FROM cw JOIN sh_tag t ON t.grn = cw.rn + 1
      )
      SELECT rn FROM cw WHERE accepted
    ), sh_kept AS (
      SELECT t.ts_code, t.ev_rn, t.end_rn, t.ev_ret5, t.lev_sh
      FROM sh_tag t JOIN sh_capw c ON c.rn = t.grn
    ), b5n AS (
      SELECT ts_code, time, t4, dense_rank() OVER (PARTITION BY ts_code ORDER BY t4) AS rn4 FROM b5
    ), sh_cov AS (  -- 本桶状态（只许用在**桶末根**）
      SELECT n.ts_code, n.time, 1 AS sh_held, max(k.lev_sh) AS sh_lev
      FROM b5n n JOIN sh_kept k
        ON k.ts_code = n.ts_code AND n.rn4 BETWEEN k.ev_rn AND k.end_rn - 1
      GROUP BY 1, 2
    ), sh_cov_prev AS (  -- 上一桶状态（桶内其它 5m 只能用这个 = 无前视）
      SELECT n.ts_code, n.time, 1 AS sh_held, max(k.lev_sh) AS sh_lev
      FROM b5n n JOIN sh_kept k
        ON k.ts_code = n.ts_code AND n.rn4 - 1 BETWEEN k.ev_rn AND k.end_rn - 1
      GROUP BY 1, 2
    )""".format(ma_m1=ma - 1, rw=rw, thr=thr, hold=hold, tp=tp, sl=sl, min_qv=min_qv,
                min_age=min_age, cap=cap, start=start, qv_m1=119,
                lev0=lev0, lev_hi=lev_hi, lev_hi_qv=lev_hi_qv)


def signals(ctx):
    p = CONFIG["params"]
    bw = int(p["band_w"]); bk = float(p["band_k"])
    ub_thr = float(p["ub_thr"]); ub_hold = int(p["ub_hold"]); ub_ma = int(p["ub_exit_ma20"]); ub_w = float(p["ub_w"])
    lb_thr = float(p["lb_thr"]); lb_w = float(p["lb_w"])
    volx = float(p["volx"]); brthr = float(p["br_thr"])
    en_p = int(p["panic_en"]); en_ub = int(p["ub_en"]); en_lb = int(p["lb_en"])
    start = str(p["trade_start"]); lev = float(p["leverage"])
    ub_cap = int(p.get("ub_cap", 0)); lb_cap = int(p.get("lb_cap", 0))
    ubhold_h = int(p["ub_hold"]) * 4
    lbmax_h = int(p.get("lb_max_bars", 240)) * 4
    sh_w = float(p["sh_w"]); sh_prio = float(p["sh_prio"]); sh_lev0 = float(p["sh_lev"])
    # 4h 桶的「末根」偏移：4h − 一根 bar（5m ⇒ "235 minutes"）。栅格变了要跟着变，
    # 否则桶尾判定永不成立 ⇒ 该腿永远用上一桶（= 系统性迟一个桶）。
    bend = "%d minutes" % (4 * 60 - int(p.get("bar_minutes", BAR_MINUTES)))

    sql = "WITH RECURSIVE" + _panic_sql(p) + """
    , b5 AS (
      SELECT ts_code, time, open, high, low, close, amount, age_bars,
             time_bucket(INTERVAL '4 hours', time) AS t4
      FROM bars
    ), b4 AS (
      SELECT ts_code, t4, arg_min(open, time) AS o4, max(high) AS h4, min(low) AS l4,
             arg_max(close, time) AS c4, max(time) AS t4_end, sum(amount) AS amt4,
             max(age_bars) AS age5
      FROM b5 GROUP BY ts_code, t4
    )""" + _short_sql(p) + """
    , m4 AS (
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
    ), ub_seeds AS (
      SELECT DISTINCT ts_code, up_t FROM st4 WHERE up_t IS NOT NULL
    ), ub_iv AS (   -- 上轨持有区间：入场 up_t → 之后**第一个**满足退出条件的桶
      SELECT s.ts_code, s.up_t AS st_t,
             coalesce(a.en_t, s.up_t + INTERVAL '{ubhold_h} hours') AS en_t
      FROM ub_seeds s
      LEFT JOIN (
        SELECT x.ts_code, s2.up_t, min(x.t4) AS en_t
        FROM ub_seeds s2
        JOIN ex4 x ON x.ts_code = s2.ts_code AND x.t4 > s2.up_t AND x.up_exit_t IS NOT NULL
        GROUP BY 1, 2
      ) a ON a.ts_code = s.ts_code AND a.up_t = s.up_t
    ), ub_tag AS (
      SELECT *, row_number() OVER (ORDER BY epoch(st_t), ts_code) AS grn FROM ub_iv
    ), ub_capw AS ( -- 【分腿独立槽位】上轨自己的并发上限（不占别人的槽）
      WITH RECURSIVE cw(rn, open_exits, accepted) AS (
        SELECT CAST(0 AS BIGINT), CAST([] AS DOUBLE[]), FALSE
        UNION ALL
        SELECT t.grn,
               CASE WHEN len(list_filter(cw.open_exits, x -> x > epoch(t.st_t))) < {ub_cap}
                    THEN list_append(list_filter(cw.open_exits, x -> x > epoch(t.st_t)), epoch(t.en_t))
                    ELSE list_filter(cw.open_exits, x -> x > epoch(t.st_t)) END,
               CASE WHEN len(list_filter(cw.open_exits, x -> x > epoch(t.st_t))) >= {ub_cap}
                    THEN FALSE ELSE TRUE END
        FROM cw JOIN ub_tag t ON t.grn = cw.rn + 1
      )
      SELECT rn FROM cw WHERE accepted
    ), ub_kept AS (
      SELECT DISTINCT t.ts_code, t.st_t FROM ub_tag t JOIN ub_capw c ON c.rn = t.grn
    ), lb_seeds AS (
      SELECT DISTINCT ts_code, dn_trig_t FROM dnl WHERE dn_trig_t IS NOT NULL
    ), lb_iv AS (   -- 下轨持有区间：入场 dn_trig_t → 之后第一个「收盘回到 MA20」的桶
      SELECT s.ts_code, s.dn_trig_t AS st_t,
             coalesce(a.en_t, s.dn_trig_t + INTERVAL '{lbmax_h} hours') AS en_t
      FROM lb_seeds s
      LEFT JOIN (
        SELECT y.ts_code, s2.dn_trig_t, min(y.t4) AS en_t
        FROM lb_seeds s2
        JOIN dnl y ON y.ts_code = s2.ts_code AND y.t4 > s2.dn_trig_t
                  AND y.ma4 IS NOT NULL AND y.c4 >= y.ma4
        GROUP BY 1, 2
      ) a ON a.ts_code = s.ts_code AND a.dn_trig_t = s.dn_trig_t
    ), lb_tag AS (
      SELECT *, row_number() OVER (ORDER BY epoch(st_t), ts_code) AS grn FROM lb_iv
    ), lb_capw AS ( -- 【分腿独立槽位】下轨自己的并发上限
      WITH RECURSIVE cw(rn, open_exits, accepted) AS (
        SELECT CAST(0 AS BIGINT), CAST([] AS DOUBLE[]), FALSE
        UNION ALL
        SELECT t.grn,
               CASE WHEN len(list_filter(cw.open_exits, x -> x > epoch(t.st_t))) < {lb_cap}
                    THEN list_append(list_filter(cw.open_exits, x -> x > epoch(t.st_t)), epoch(t.en_t))
                    ELSE list_filter(cw.open_exits, x -> x > epoch(t.st_t)) END,
               CASE WHEN len(list_filter(cw.open_exits, x -> x > epoch(t.st_t))) >= {lb_cap}
                    THEN FALSE ELSE TRUE END
        FROM cw JOIN lb_tag t ON t.grn = cw.rn + 1
      )
      SELECT rn FROM cw WHERE accepted
    ), lb_kept AS (
      SELECT DISTINCT t.ts_code, t.st_t FROM lb_tag t JOIN lb_capw c ON c.rn = t.grn
    ), leg4 AS (
      SELECT l4.ts_code, l4.t4, l4.t4_end,
             CASE WHEN up_t IS NOT NULL AND t4 >= up_t AND (up_exit IS NULL OR up_t > up_exit)
                       AND uk.st_t IS NOT NULL THEN 1 ELSE 0 END AS held_up,
             CASE WHEN dn_trig_t IS NOT NULL AND (dn_back_t IS NULL OR dn_trig_t > dn_back_t)
                       AND lk.st_t IS NOT NULL THEN 1 ELSE 0 END AS held_dn,
             CASE WHEN up_t IS NOT NULL AND t4 >= up_t AND (up_exit IS NULL OR up_t > up_exit)
                  THEN (ma4 + {bk} * sd4) / NULLIF(c4, 0) ELSE 9 END AS prio_up,
             CASE WHEN dn_trig_t IS NOT NULL AND (dn_back_t IS NULL OR dn_trig_t > dn_back_t)
                  THEN -(ma4 - {bk} * sd4) / NULLIF(c4, 0) ELSE 9 END AS prio_dn
      FROM l4
      LEFT JOIN ub_kept uk ON uk.ts_code = l4.ts_code AND uk.st_t = l4.up_t
      LEFT JOIN lb_kept lk ON lk.ts_code = l4.ts_code AND lk.st_t = l4.dn_trig_t
    ), j AS (
      SELECT s.ts_code, s.time,
             -- 🔴 `panic_en=0` 必须真短路：首版 sg 直接读 held_p ⇒ 关不掉（死参数），
             --    边际贡献实验会得到"关掉恐慌腿绩效逐位不变"的假结论（2026-10-31 踩）。
             CASE WHEN {en_p} = 0 THEN 0 ELSE coalesce(pb.held_p, 0) END AS held_p,
             CASE WHEN {en_p} = 0 THEN 0.0 ELSE coalesce(pb.w_p, 0) END AS w_p,
             coalesce(pb.lev_p, {lev}) AS lev_p,
             coalesce(pb.drop_x, 0) AS drop_x,
             -- 4h 桶必须**完整**才可用本桶信号（数据截断在桶中间时用 t4_end 算 = 前视）
             CASE WHEN s.time = g.t4_end AND g.t4_end >= g.t4 + INTERVAL '{bend}'
                  THEN g.held_up ELSE gp.held_up END AS held_up,
             CASE WHEN s.time = g.t4_end AND g.t4_end >= g.t4 + INTERVAL '{bend}'
                  THEN g.held_dn ELSE gp.held_dn END AS held_dn,
             CASE WHEN s.time = g.t4_end AND g.t4_end >= g.t4 + INTERVAL '{bend}'
                  THEN g.prio_up ELSE gp.prio_up END AS prio_up,
             CASE WHEN s.time = g.t4_end AND g.t4_end >= g.t4 + INTERVAL '{bend}'
                  THEN g.prio_dn ELSE gp.prio_dn END AS prio_dn,
             -- 【R3】做空腿：完整桶末根用本桶状态，其余用上一桶（无前视）
             -- 🔴 en_sh=0 必须**彻底关掉**（首版踩过：ELSE 分支仍读 cp.sh_held ⇒
             --    对照 run 与原版逐位相同、'关掉做空腿'其实没关，归因全废）
             CASE WHEN {en_sh} = 0 THEN 0
                  WHEN s.time = g.t4_end AND g.t4_end >= g.t4 + INTERVAL '{bend}'
                  THEN coalesce(cn.sh_held, 0) ELSE coalesce(cp.sh_held, 0) END AS held_sh,
             CASE WHEN {en_sh} = 0 THEN {sh_lev0}
                  WHEN s.time = g.t4_end AND g.t4_end >= g.t4 + INTERVAL '{bend}'
                  THEN coalesce(cn.sh_lev, {sh_lev0}) ELSE coalesce(cp.sh_lev, {sh_lev0}) END AS lev_sh
      FROM b5 s
      LEFT JOIN p_bar pb ON pb.ts_code = s.ts_code AND pb.time = s.time
      LEFT JOIN leg4 g  ON g.ts_code  = s.ts_code AND g.t4  = s.t4
      LEFT JOIN leg4 gp ON gp.ts_code = s.ts_code AND gp.t4 = s.t4 - INTERVAL '4 hours'
      LEFT JOIN sh_cov cn ON cn.ts_code = s.ts_code AND cn.time = s.time
      LEFT JOIN sh_cov_prev cp ON cp.ts_code = s.ts_code AND cp.time = s.time
    ), kk AS (
      SELECT * FROM j WHERE time >= TIMESTAMP '{start}'
    ), sg AS (
      SELECT *,
             -- 方向：做空腿持有中 => -1（最优先）；否则多头三腿任一 => +1
             CASE WHEN held_sh = 1 THEN -1
                  WHEN held_p = 1 OR held_up = 1 OR held_dn = 1 THEN 1
                  ELSE 0 END AS sig,
             CASE WHEN held_sh = 1 THEN {sh_w}
                  WHEN held_p = 1 THEN w_p
                  WHEN held_up = 1 THEN {ub_w}
                  WHEN held_dn = 1 THEN {lb_w}
                  ELSE 0 END AS w_tgt,
             CASE WHEN held_sh = 1 THEN {sh_prio}
                  WHEN held_p = 1 THEN -coalesce(drop_x, 0)
                  WHEN held_up = 1 THEN prio_up
                  WHEN held_dn = 1 THEN prio_dn
                  ELSE 9 END AS prio,
             CASE WHEN held_sh = 1 THEN lev_sh
                  WHEN held_p = 1 THEN lev_p ELSE {lev} END AS lev_out
      FROM kk
    ), sg2 AS (
      -- 🔴 2026-11-01（承接老板拍板 B / DEF-20261031-03，与 `crypto_magic_r1_b.py` 同口径）：
      --    **每根 bar 都发当前腿的目标权重**，不再只在信号边沿发。
      --    旧写法（`sig<>0 AND lag(sig)<>sig`）的问题：一个信号段内**腿切换**（恐慌腿到期 →
      --    布林下轨接力）时 `sig` 不归零 ⇒ 权重永远停在进场那根腿的口径上（实证见 R1B 的
      --    同一修复：MASK 恐慌腿 0.122 一路持有，正确值 0.052）。
      --    段内不变时 w_tgt 值不变 ⇒ `weight_rebalance=true` 下不产生额外调仓；腿变了立刻反映。
      SELECT *,
             CASE WHEN sig <> 0 THEN w_tgt ELSE 0.000001 END AS w_edge,
             CASE WHEN sig <> 0 THEN lev_out ELSE {lev} END AS lev_edge
      FROM sg
    )
    SELECT ts_code, time, CAST(sig AS INTEGER) AS signal, w_edge AS weight, prio, lev_edge AS leverage
    FROM sg2
    ORDER BY time, ts_code
    """.format(bwm1=bw-1, bk=bk, ub_thr=ub_thr, lb_thr=lb_thr, ubma=ub_ma, ubhold=ub_hold,
               ub_w=ub_w, lb_w=lb_w, volx=volx, brthr=brthr,
               ub_cap=ub_cap, lb_cap=lb_cap, ubhold_h=ubhold_h, lbmax_h=lbmax_h,
               enub=en_ub, enlb=en_lb, en_p=en_p, start=start, lev=lev, bend=bend,
               en_sh=int(p.get("sh_en", 1)), sh_w=sh_w, sh_prio=sh_prio, sh_lev0=sh_lev0)
    return ctx.sql_signal(sql)
