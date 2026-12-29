# -*- coding: utf-8 -*-
"""
Magic ISOI + Momo v1 —— 4h 拥挤度反向（两腿）+ 4h 绝对动量（第三腿），单账户合并。

基线 = 已注册的 Magic ISOI v1（IS 2.361743 / OOS 2.448455 / 全窗 2.339471，MDD 16.29%）。
本件在它之上并入一条动量腿（老板 2026-12-05 令：回到合并单一策略）：

  1) 备选池按季度滚动刷新（每季首日按过去 6 个月均成交额取前 30，PIT）；
  2) 交易池 = 固定 5 + 浮动 5（qv20 名次规则，事件驱动）；
  3) 浮动槽单笔权重 weight_float 0.18；
  4) 新空腿出场线 0.65；
  5) 多头 BTC 趋势闸（只在 BTC 站上 300 根均线时做多）；
  6) 空头持久确认按市场状态切换（上行市要求连续 3 根、下行市第一根即可）；
  7) **动量腿（第三腿）**：每根 4h bar 算过去 momo_lb(30) 根涨幅，> momo_enter(0.50) 且未持仓
     ⇒ 做多；最多 momo_pos(5) 槽，每槽 momo_weight(0.0225)，持有 momo_hold(18) 根后无条件平仓。
     平仓后该标的必须先让涨幅跌破门槛、再从上方突破，才允许重开（armed 语义）——
     这一条是防止「平仓当根立刻重开」把固定持有期变成无限持有（原版踩过，见 .NOTES.md §四）。

动量腿与 iso 腿**互斥**：iso 有信号的标的不参与动量腿（避免同一 (ts_code, time) 重复写行）。

口径：本金 1000 USDT、fill-mode next_open、converge 4、exit-fill taker、crypto-anchor prev、
资金费 live、逐仓、杠杆 2x（只作保证金效率，名义由 weight 决定）。

实测（注册位）：IS 2024-2025 +1060.69% / 3.134411 / 15.63%；
OOS 2026 +168.75% / 2.699608 / 13.82%；全窗 2024-01~2026-12 +2909.14% / 2.930989 / 15.63%（verdict 合格）。
"""

CONFIG = {'name': 'crypto_magic_w77_a2', 'market': 'crypto', 'desc': 'W77 A2: G1 with 4h-only manage (drop 23:59:59 day-end hook), trim_at=4.00% ; W69 G1: W63 M2 explicit-leg (4h grid) + H2 300USDT conservative precision gate (3*min_open_qty(px)*px <= N, N=45 fixed; filter constants from M0 300usdt_filter_rules.json; px=decision-time 4h close)', 'bars': 'crypto:4h', 'freq': '240min', 'period': ['20220101', '20261118'], 'funding': 'live', 'bars_start': '20230820', 'crypto_columns': ['lsr_last', 'oi_last', 'qv20', 'taker_buy_ratio', 'top_lsr_last', 'funding_3d'], 'bars_warmup_bars': 800, 'universe': ['crypto:1000BONKUSDT,1000FLOKIUSDT,1000PEPEUSDT,1000SATSUSDT,1000SHIBUSDT,1MBABYDOGEUSDT,AAVEUSDT,ACTUSDT,ADAUSDT,AIAUSDT,AKEUSDT,APEUSDT,APTUSDT,ARBUSDT,ARKUSDT,ARPAUSDT,ASTERUSDT,AVAXUSDT,AVNTUSDT,BANKUSDT,BCHUSDT,BEATUSDT,BNBUSDT,BOMEUSDT,BTCUSDT,CFXUSDT,COAIUSDT,COMPUSDT,CRVUSDT,CYBERUSDT,DASHUSDT,DOGEUSDT,DOGSUSDT,DOTUSDT,DYDXUSDT,ENAUSDT,ETCUSDT,ETHFIUSDT,ETHUSDT,FARTCOINUSDT,FETUSDT,FILUSDT,GALAUSDT,GASUSDT,GIGGLEUSDT,HBARUSDT,HYPEUSDT,IDUSDT,INJUSDT,IOUSDT,KAITOUSDT,LABUSDT,LAYERUSDT,LINKUSDT,LTCUSDT,MASKUSDT,MOODENGUSDT,MOVEUSDT,MTLUSDT,MUSDT,MYXUSDT,NEARUSDT,NEIROUSDT,NOTUSDT,ONDOUSDT,OPUSDT,ORDIUSDT,PAXGUSDT,PENGUUSDT,PEOPLEUSDT,PIPPINUSDT,PNUTUSDT,POPCATUSDT,PUMPUSDT,RAVEUSDT,RIVERUSDT,RUNEUSDT,SEIUSDT,SIRENUSDT,SOLUSDT,SPKUSDT,SUIUSDT,TAOUSDT,TIAUSDT,TRBUSDT,TRUMPUSDT,UNIUSDT,USUALUSDT,VIRTUALUSDT,WIFUSDT,WLDUSDT,WLFIUSDT,XLMUSDT,XPLUSDT,XRPUSDT,ZECUSDT,ZROUSDT,1000LUNCUSDT,ATOMUSDT,AXSUSDT,BIGTIMEUSDT,BLURUSDT,EGLDUSDT,GMTUSDT,ICPUSDT,IMXUSDT,IOTAUSDT,LDOUSDT,LUNA2USDT,MEMEUSDT,MINAUSDT,PYTHUSDT,SANDUSDT,STXUSDT,SUSHIUSDT,YFIUSDT'], 'params': {'weight': 0.15, 'weight_bear': 0.18, 'leverage': 2.0, 'trim_at': 0.04, 'trim_frac': 0.3333333333, 'momo_on': 0.0, 'momo_enter': 0.5, 'momo_hold': 18, 'momo_pos': 5, 'momo_weight': 0.0225, 'momo_lb': 30, 'iso_scale': 1.0, 'lookback': 720, 'exclude_n': 1, 'short_enter_lsr': 0.8, 'short_enter_oi': 0.85, 'short_require_oi_chg': True, 'short_atr_max': 0.0592, 'short_btc_ret24_max': 0.05, 'short_btc_ma_max': 0.1, 'vt_on': 1.0, 'vt_win': 60.0, 'vt_lo': 0.5, 'vt_hi': 1.35, 'short_mode': 1.0, 'new_enter_lsr': 0.85, 'new_exit_lsr': 0.65, 'new_atr_mult': 2.5, 'er_win': 120.0, 'er_enter': 0.2, 'er_exit': 0.12, 'qv_min': 10000000.0, 'n_active': 10.0, 'pool_check': 0.5, 'pool_fill': 0.0, 'pool_mode': 1.0, 'qv_enter_rank': 5.0, 'qv_exit_rank': 10.0, 'qv_margin': 2.0, 'vt_core': 0.0, 'pool_exit': 1.0, 'weight_float': 0.18, 'cand_roll': 1.0, 'cand_n': 30.0, 'cand_win_bars': 1080.0, 'cand_min_bars': 500.0, 'cand_every_m': 3.0, 'edge_min': 0.0, 'long_enter': 0.15, 'long_exit': 0.55, 'long_atr_mult': 2.5, 'new_require_oi': 0.0, 'new_oi_min': 0.9, 'new_require_oi_chg': 0.0, 'long_btc_gate': 1.0, 'long_trail': 0.0, 'long_trail_k': 2.5, 'long_tbr_max': 1.01, 'short_tbr_min': -0.01, 'long_btc_min': 0.0, 'short_btc_gate': 0.0, 'btc_ma_win': 300.0, 'long_btc_soft': 0.0, 'min_obs': 600.0, 'short_bounce_k': 0.0, 'short_ma_gate': 0.0, 'short_top_max': 1.01, 'short_dwell': 3.0, 'short_dwell_regime': 1.0, 'trade_start': '2024-02-01', 'leg_sh_on': True, 'leg_lb_on': True, 'leg_pn_on': True, 'leg_ub_on': True, 'sh_frac': 0.0618485, 'lb_frac': 0.0618485, 'pn_frac': 0.05, 'ub_frac': 0.0333333333, 'sh_lev': 3.0, 'lb_lev': 3.0, 'pn_lev': 3.0, 'ub_lev': 3.0, 'lb_stop': 0.2, 'pn_stop': 0.2, 'ub_stop': 0.2, 'grid_hours': 4, 'sh_phase': 0, 'lb_phase': 0, 'pn_phase': 0, 'ub_phase': 0, 'sched_expo_cal': 1.0, 'sh_liq_mult': 1.0, 'sh_liq_qv_th': 200000000.0, 'sh_ma_win': 300, 'sh_mom_bars': 30, 'sh_qv_win': 120, 'sh_qv_bars_per_day': 6.0, 'sh_rally_th': 0.15, 'sh_qv_min': 100000000.0, 'sh_min_rn': 2400, 'sh_hold_bars': 40, 'sh_target': 0.09, 'sh_stop': 0.2, 'sh_signal_from': '2022-02-01', 'lb_win': 20, 'lb_sd_mult': 2.0, 'lb_ratio_min': 1.05, 'lb_funding_max': 0.0008, 'pn_sig_win': 60, 'pn_vol_win': 30, 'pn_r1_th': -0.08, 'pn_r3_th': -0.12, 'pn_severe_mult': 1.5, 'pn_hold_bars': 3, 'pn_rank_cap': 10, 'ub_boll_win': 20, 'ub_ma_win': 50, 'ub_amt_win': 60, 'ub_boll_k': 2.0, 'ub_ratio_max': 0.95, 'ub_amt_mult': 3.0, 'ub_breadth_min': 0.2, 'ub_hold_bars': 4, 'exit_semantics': 'per_leg', 'exit_semantics_ref': 'DEF-20261103-19', 'exit_semantics_text': '多腿合一：每腿各自持有上限（sh 40 根 4h、pn 3 根、ub 4 根 4h、lb 按布林出场）；sh 腿连续触发按 span 并集叠加 ⇒ 合并仓位无单一持仓上限、也无单一平仓触发价', 'weight_rebalance': True, 'rebalance_tol': 0.005, 'fusion_v1_scale': 1.0, 'fusion_r5_scale': 1.0, 'fusion_sym_cap': 0.0, 'fusion_r5_on': 1.0, 's2_slots': 4, 's2_trim_emul': 0.0, 's2_manage_trim': 1.0, 's2_pool5': 0.0, 's2_gate': 1.0, 's2_gate_ret': -0.03, 's2_gate_vol': 0.5, 's2_gate_win': 60, 'h2_slot_usdt': 45.0}}
REQUIRES = {"fields": [], "warmup_bars": 0}

SYMS = ["1000BONKUSDT","1000FLOKIUSDT","1000PEPEUSDT","1000SATSUSDT","1000SHIBUSDT","1MBABYDOGEUSDT","AAVEUSDT","ACTUSDT","ADAUSDT","AIAUSDT","AKEUSDT","APEUSDT","APTUSDT","ARBUSDT","ARKUSDT","ARPAUSDT","ASTERUSDT","AVAXUSDT","AVNTUSDT","BANKUSDT","BCHUSDT","BEATUSDT","BNBUSDT","BOMEUSDT","BTCUSDT","CFXUSDT","COAIUSDT","COMPUSDT","CRVUSDT","CYBERUSDT","DASHUSDT","DOGEUSDT","DOGSUSDT","DOTUSDT","DYDXUSDT","ENAUSDT","ETCUSDT","ETHFIUSDT","ETHUSDT","FARTCOINUSDT","FETUSDT","FILUSDT","GALAUSDT","GASUSDT","GIGGLEUSDT","HBARUSDT","HYPEUSDT","IDUSDT","INJUSDT","IOUSDT","KAITOUSDT","LABUSDT","LAYERUSDT","LINKUSDT","LTCUSDT","MASKUSDT","MOODENGUSDT","MOVEUSDT","MTLUSDT","MUSDT","MYXUSDT","NEARUSDT","NEIROUSDT","NOTUSDT","ONDOUSDT","OPUSDT","ORDIUSDT","PAXGUSDT","PENGUUSDT","PEOPLEUSDT","PIPPINUSDT","PNUTUSDT","POPCATUSDT","PUMPUSDT","RAVEUSDT","RIVERUSDT","RUNEUSDT","SEIUSDT","SIRENUSDT","SOLUSDT","SPKUSDT","SUIUSDT","TAOUSDT","TIAUSDT","TRBUSDT","TRUMPUSDT","UNIUSDT","USUALUSDT","VIRTUALUSDT","WIFUSDT","WLDUSDT","WLFIUSDT","XLMUSDT","XPLUSDT","XRPUSDT","ZECUSDT","ZROUSDT"]

FILT = {
    '1000BONKUSDT': (1.0, 1.0, 50000000.0, 5.0),
    '1000FLOKIUSDT': (1.0, 1.0, 6000000.0, 5.0),
    '1000LUNCUSDT': (1.0, 1.0, 3000000.0, 5.0),
    '1000PEPEUSDT': (1.0, 1.0, 100000000.0, 5.0),
    '1000SATSUSDT': (1.0, 1.0, 6000000000.0, 5.0),
    '1000SHIBUSDT': (1.0, 1.0, 70000000.0, 5.0),
    '1MBABYDOGEUSDT': (1.0, 1.0, 200000000.0, 5.0),
    'AAVEUSDT': (0.1, 0.1, 9000.0, 5.0),
    'ACTUSDT': (1.0, 1.0, 5000000.0, 5.0),
    'ADAUSDT': (1.0, 1.0, 3000000.0, 5.0),
    'AIAUSDT': (1.0, 1.0, 1000000.0, 5.0),
    'AKEUSDT': (1.0, 1.0, 270000000.0, 5.0),
    'APEUSDT': (1.0, 1.0, 2000000.0, 5.0),
    'APTUSDT': (0.1, 0.1, 300000.0, 5.0),
    'ARBUSDT': (0.1, 0.1, 6000000.0, 5.0),
    'ARKUSDT': (1.0, 1.0, 600000.0, 5.0),
    'ARPAUSDT': (1.0, 1.0, 8000000.0, 5.0),
    'ASTERUSDT': (1.0, 1.0, 400000.0, 5.0),
    'ATOMUSDT': (0.01, 0.01, 200000.0, 5.0),
    'AVAXUSDT': (1.0, 1.0, 50000.0, 5.0),
    'AVNTUSDT': (1.0, 1.0, 700000.0, 5.0),
    'AXSUSDT': (1.0, 1.0, 200000.0, 5.0),
    'BANKUSDT': (1.0, 1.0, 3000000.0, 5.0),
    'BCHUSDT': (0.001, 0.001, 2000.0, 20.0),
    'BEATUSDT': (1.0, 1.0, 700000.0, 5.0),
    'BIGTIMEUSDT': (1.0, 1.0, 13000000.0, 5.0),
    'BLURUSDT': (1.0, 1.0, 20000000.0, 5.0),
    'BNBUSDT': (0.01, 0.01, 2000.0, 5.0),
    'BOMEUSDT': (1.0, 1.0, 130000000.0, 5.0),
    'BTCUSDT': (0.001, 0.001, 120.0, 50.0),
    'CFXUSDT': (1.0, 1.0, 3000000.0, 5.0),
    'COAIUSDT': (1.0, 1.0, 300000.0, 5.0),
    'COMPUSDT': (0.001, 0.001, 7000.0, 5.0),
    'CRVUSDT': (0.1, 0.1, 600000.0, 5.0),
    'CYBERUSDT': (0.1, 0.1, 400000.0, 5.0),
    'DASHUSDT': (0.001, 0.001, 3000.0, 5.0),
    'DOGEUSDT': (1.0, 1.0, 30000000.0, 5.0),
    'DOGSUSDT': (1.0, 1.0, 2000000000.0, 5.0),
    'DOTUSDT': (0.1, 0.1, 400000.0, 5.0),
    'DYDXUSDT': (0.1, 0.1, 1000000.0, 5.0),
    'EGLDUSDT': (0.1, 0.1, 30000.0, 5.0),
    'ENAUSDT': (1.0, 1.0, 2000000.0, 5.0),
    'ETCUSDT': (0.01, 0.01, 40000.0, 20.0),
    'ETHFIUSDT': (0.1, 0.1, 300000.0, 5.0),
    'ETHUSDT': (0.001, 0.001, 2000.0, 20.0),
    'FARTCOINUSDT': (0.1, 0.1, 1500000.0, 5.0),
    'FETUSDT': (1.0, 1.0, 900000.0, 5.0),
    'FILUSDT': (0.1, 0.1, 600000.0, 5.0),
    'GALAUSDT': (1.0, 1.0, 50000000.0, 5.0),
    'GASUSDT': (0.1, 0.1, 60000.0, 5.0),
    'GIGGLEUSDT': (0.01, 0.01, 5000.0, 5.0),
    'GMTUSDT': (1.0, 1.0, 11000000.0, 5.0),
    'HBARUSDT': (1.0, 1.0, 5000000.0, 5.0),
    'HYPEUSDT': (0.01, 0.01, 20000.0, 5.0),
    'ICPUSDT': (1.0, 1.0, 200000.0, 5.0),
    'IDUSDT': (1.0, 1.0, 3000000.0, 5.0),
    'IMXUSDT': (1.0, 1.0, 1000000.0, 5.0),
    'INJUSDT': (0.1, 0.1, 40000.0, 5.0),
    'IOTAUSDT': (0.1, 0.1, 4000000.0, 5.0),
    'IOUSDT': (0.1, 0.1, 500000.0, 5.0),
    'KAITOUSDT': (0.1, 0.1, 300000.0, 5.0),
    'LABUSDT': (1.0, 1.0, 1300000.0, 5.0),
    'LAYERUSDT': (0.1, 0.1, 1100000.0, 5.0),
    'LDOUSDT': (1.0, 1.0, 500000.0, 5.0),
    'LINKUSDT': (0.01, 0.01, 50000.0, 20.0),
    'LTCUSDT': (0.001, 0.001, 100000.0, 20.0),
    'LUNA2USDT': (1.0, 1.0, 2000000.0, 5.0),
    'MASKUSDT': (1.0, 1.0, 300000.0, 5.0),
    'MEMEUSDT': (1.0, 1.0, 200000000.0, 5.0),
    'MINAUSDT': (1.0, 1.0, 2000000.0, 5.0),
    'MOODENGUSDT': (1.0, 1.0, 2000000.0, 5.0),
    'MOVEUSDT': (1.0, 1.0, 10000000.0, 5.0),
    'MTLUSDT': (1.0, 1.0, 300000.0, 5.0),
    'MUSDT': (1.0, 1.0, 200000.0, 5.0),
    'MYXUSDT': (1.0, 1.0, 1100000.0, 5.0),
    'NEARUSDT': (1.0, 1.0, 400000.0, 5.0),
    'NEIROUSDT': (1.0, 1.0, 900000000.0, 5.0),
    'NOTUSDT': (1.0, 1.0, 200000000.0, 5.0),
    'ONDOUSDT': (0.1, 0.1, 900000.0, 5.0),
    'OPUSDT': (0.1, 0.1, 2000000.0, 5.0),
    'ORDIUSDT': (0.1, 0.1, 30000.0, 5.0),
    'PAXGUSDT': (0.001, 0.001, 200.0, 5.0),
    'PENGUUSDT': (1.0, 1.0, 20000000.0, 5.0),
    'PEOPLEUSDT': (1.0, 1.0, 13000000.0, 5.0),
    'PIPPINUSDT': (1.0, 1.0, 4000000.0, 5.0),
    'POPCATUSDT': (1.0, 1.0, 2000000.0, 5.0),
    'PUMPUSDT': (1.0, 1.0, 90000000.0, 5.0),
    'PYTHUSDT': (1.0, 1.0, 3000000.0, 5.0),
    'RAVEUSDT': (1.0, 1.0, 300000.0, 5.0),
    'RIVERUSDT': (0.1, 0.1, 50000.0, 5.0),
    'RUNEUSDT': (1.0, 1.0, 300000.0, 5.0),
    'SANDUSDT': (1.0, 1.0, 3000000.0, 5.0),
    'SEIUSDT': (1.0, 1.0, 3000000.0, 5.0),
    'SIRENUSDT': (1.0, 1.0, 3000000.0, 5.0),
    'SOLUSDT': (0.01, 0.01, 80000.0, 5.0),
    'SPKUSDT': (1.0, 1.0, 4000000.0, 5.0),
    'STXUSDT': (1.0, 1.0, 700000.0, 5.0),
    'SUIUSDT': (0.1, 0.1, 600000.0, 5.0),
    'SUSHIUSDT': (1.0, 1.0, 500000.0, 5.0),
    'TAOUSDT': (0.001, 0.001, 2000.0, 5.0),
    'TIAUSDT': (1.0, 1.0, 1000000.0, 5.0),
    'TRBUSDT': (0.1, 0.1, 5000.0, 5.0),
    'TRUMPUSDT': (0.01, 0.01, 1000000.0, 5.0),
    'UNIUSDT': (1.0, 1.0, 100000.0, 5.0),
    'USUALUSDT': (1.0, 1.0, 7000000.0, 5.0),
    'VIRTUALUSDT': (0.1, 0.1, 200000.0, 5.0),
    'WIFUSDT': (0.1, 0.1, 700000.0, 5.0),
    'WLDUSDT': (1.0, 1.0, 700000.0, 5.0),
    'WLFIUSDT': (1.0, 1.0, 8000000.0, 5.0),
    'XLMUSDT': (1.0, 1.0, 2000000.0, 5.0),
    'XPLUSDT': (1.0, 1.0, 2000000.0, 5.0),
    'XRPUSDT': (0.1, 0.1, 2000000.0, 5.0),
    'YFIUSDT': (0.001, 0.001, 40.0, 5.0),
    'ZECUSDT': (0.001, 0.001, 2000.0, 5.0),
    'ZROUSDT': (0.1, 0.1, 200000.0, 5.0),
}

FIXED5 = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT"]
CAND = [s for s in SYMS if s not in FIXED5]
FLOAT_N = 5

WIN, MINP, LAG, ATR_N, H, ATR_MULT = 300, 100, 6, 14, 6, 2.50
LONG_ENTER, LONG_EXIT = 0.15, 0.55
SHORT_ENTER_LSR, SHORT_ENTER_OI, SHORT_EXIT_OI = 0.80, 0.90, 0.55
SHORT_EXIT_PROFIT, SHORT_EXIT_UNDER = 0.30, 0.65
SHORT_ATR_MAX, SHORT_BTC_RET24_MAX, SHORT_BTC_MA_MAX = 0.0592, 0.05, 0.10

_QDATES = ["2022-01-01", "2022-04-01", "2022-07-01", "2022-10-01",
           "2023-01-01", "2023-04-01", "2023-07-01", "2023-10-01",
           "2024-01-01", "2024-04-01", "2024-07-01", "2024-10-01",
           "2025-01-01", "2025-04-01", "2025-07-01", "2025-10-01",
           "2026-01-01", "2026-04-01", "2026-07-01", "2026-10-01"]



def _feasible(sym, px, N):
    """300 USDT 动态精度闸（M0 口径，保守）：3 * min_open_qty(px) * px <= N。"""
    f = FILT.get(sym)
    if f is None:
        return False
    if px != px or px <= 0.0:
        return False
    step, mq, mx, mn = f
    a = np.ceil(mq / step - 1e-9) * step
    b = np.ceil(mn / px / step - 1e-9) * step
    moq = a if a > b else b
    if moq > mx:
        return False
    return 3.0 * moq * px <= N * (1.0 + 1e-12)


def _close4h_all(ctx, tl, syms_all):
    """syms_all 的 4h 收盘价（决策时刻已知价），对齐到调度时间轴 tl。"""
    sym_lit = ",".join("'" + str(s_) + "'" for s_ in syms_all)
    q = ("SELECT ts_code, time_bucket(INTERVAL '4 hours', time) AS time, arg_max(close, time) AS close"
         " FROM bars WHERE ts_code IN (" + sym_lit + ") GROUP BY 1, 2")
    dd = ctx.sql(q)
    dd["time"] = pd.to_datetime(dd["time"])
    px = dd.pivot(index="time", columns="ts_code", values="close").reindex(tl).sort_index()
    out = np.full((len(tl), len(syms_all)), np.nan, dtype=float)
    for j, s_ in enumerate(syms_all):
        if s_ in px.columns:
            out[:, j] = px[s_].to_numpy(float)
    return out


def _panels(b):
    btc = b[b["ts_code"] == "BTCUSDT"].sort_values("time").set_index("time")
    bc = btc["close"].astype(float)
    _bw = int(float(CONFIG["params"].get("btc_ma_win") or WIN))
    btb = pd.DataFrame({"btc_ma": bc / bc.rolling(_bw, min_periods=MINP).mean() - 1.0,
                        "btc_ret24": bc / bc.shift(LAG) - 1.0})
    out = {}
    for s in SYMS:
        g = b[b["ts_code"] == s].sort_values("time").set_index("time")
        if len(g) == 0:
            continue
        o = pd.DataFrame(index=g.index)
        o["close"] = g["close"].astype(float)
        tr = pd.concat([g["high"] - g["low"],
                        (g["high"] - g["close"].shift()).abs(),
                        (g["low"] - g["close"].shift()).abs()], axis=1).max(axis=1)
        o["atr_frac"] = tr.rolling(ATR_N).mean() / o["close"]
        o["lsr_pct"] = g["lsr_last"].astype(float).rolling(WIN, min_periods=MINP).rank(pct=True)
        o["oi_pct"] = g["oi_last"].astype(float).rolling(WIN, min_periods=MINP).rank(pct=True)
        o["oi_chg24"] = g["oi_last"].astype(float) / g["oi_last"].astype(float).shift(LAG) - 1.0
        o["tbr_pct"] = g["taker_buy_ratio"].astype(float).rolling(WIN, min_periods=MINP).rank(pct=True)
        o["n_obs"] = g["lsr_last"].notna().cumsum().astype(float)
        o["ma21"] = o["close"].rolling(21).mean()
        o["top_pct"] = g["top_lsr_last"].astype(float).rolling(WIN, min_periods=MINP).rank(pct=True)
        o["btc_ret24"] = btb["btc_ret24"].reindex(o.index)
        o["btc_ma"] = btb["btc_ma"].reindex(o.index)
        out[s] = o
    return out


def _edge_score(d, t0, lookback):
    pos = d.index.searchsorted(t0)
    a = max(0, pos - lookback); bb = pos - H
    if bb - a < 200:
        return np.nan
    w = d.iloc[a:bb]
    fwd = w["close"].shift(-H) / w["close"] - 1.0
    ok = fwd.notna()
    if ok.sum() < 100:
        return np.nan
    base = float(fwd[ok].mean())
    lc = ok & (w["lsr_pct"] <= LONG_ENTER)
    sc = ok & (w["lsr_pct"] >= SHORT_ENTER_LSR) & (w["oi_pct"] >= SHORT_ENTER_OI) & (w["oi_chg24"] > 0)
    lg = float(fwd[lc].mean()) if lc.sum() >= 25 else np.nan
    sh = float(fwd[sc].mean()) if sc.sum() >= 5 else np.nan
    le = (lg - base) if lg == lg else np.nan
    se = (base - sh) if sh == sh else np.nan
    return le + 0.5 * se if le == le else np.nan


def _selections(P, lookback, n_excl):
    out = {}
    for q in _QDATES:
        t0 = pd.to_datetime(q)
        sc = {}
        for s in SYMS:
            if s not in P:
                continue
            v = _edge_score(P[s], t0, lookback)
            if v == v:
                sc[s] = v
        if len(sc) < 8:
            continue
        ser = pd.Series(sc).sort_values()
        bad = [k for k, v in ser.items() if v < 0][:n_excl]
        out[t0] = set(SYMS) - set(bad)
    return out


def _mask_for(idx, s, sel):
    """默认全开，只在「该季被排除」的区间内关闭 —— 与 修正_4h与1h.py::mask_for 同语义。"""
    m = np.ones(len(idx), dtype=bool)
    t0s = sorted(sel.keys())
    for i, t0 in enumerate(t0s):
        if s in sel[t0]:
            continue
        if i + 1 < len(t0s):
            m[(idx >= t0) & (idx < t0s[i + 1])] = False
        else:
            m[idx >= t0] = False
    return m


def _machine(d, ok, P, blk=None):
    L_ = d["lsr_pct"].to_numpy(float); O_ = d["oi_pct"].to_numpy(float); dO = d["oi_chg24"].to_numpy(float)
    C_ = d["close"].to_numpy(float); A_ = d["atr_frac"].to_numpy(float)
    b25 = d["btc_ret24"].to_numpy(float); bm = d["btc_ma"].to_numpy(float)
    TB_ = d["tbr_pct"].to_numpy(float)
    NO_ = d["n_obs"].to_numpy(float)
    MA21_ = d["ma21"].to_numpy(float)
    TP_ = d["top_pct"].to_numpy(float)
    _dwell = int(float(P["short_dwell"]))
    _cnt = 0
    n = len(d); x = np.zeros(n, np.int8)
    lo = sh = sn = 0
    lo_p = lo_a = sh_p = sh_a = sn_p = sn_a = np.nan
    lo_pk = np.nan
    sn_lo = np.nan
    mode = int(round(float(P["short_mode"])))
    blk_ = ok if blk is None else blk
    for tpi in range(n):
        a = A_[tpi]
        if not ok[tpi] or NO_[tpi] < float(P["min_obs"]):
            lo = 0; sh = 0; sn = 0
            x[tpi] = 0
            continue
        if lo == 1:
            if int(P["long_trail"]) > 0:
                if C_[tpi] > lo_pk:
                    lo_pk = C_[tpi]
                if (lo_pk - C_[tpi]) / lo_pk >= float(P["long_trail_k"]) * lo_a:
                    lo = 0
            elif lo_p == lo_p and lo_a == lo_a and (lo_p - C_[tpi]) / lo_p >= float(P["long_atr_mult"]) * lo_a:
                lo = 0
            if lo == 1 and L_[tpi] == L_[tpi] and L_[tpi] >= float(P["long_exit"]):
                lo = 0
        else:
            _btc_ok = True
            if int(P["long_btc_gate"]) > 0:
                _btc_ok = (bm[tpi] == bm[tpi] and bm[tpi] > float(P["long_btc_min"]))
            _tb_ok = (TB_[tpi] == TB_[tpi] and TB_[tpi] <= float(P["long_tbr_max"]))
            if blk_[tpi] and _btc_ok and _tb_ok and L_[tpi] == L_[tpi] and L_[tpi] <= float(P["long_enter"]):
                lo = 1; lo_p = C_[tpi]; lo_a = a; lo_pk = C_[tpi]
        if sh == 1:
            if sh_p == sh_p and sh_a == sh_a and (C_[tpi] - sh_p) / sh_p >= ATR_MULT * sh_a:
                sh = 0
            else:
                theta = SHORT_EXIT_PROFIT if (sh_p == sh_p and C_[tpi] < sh_p) else SHORT_EXIT_UNDER
                if (L_[tpi] == L_[tpi] and L_[tpi] <= theta) or (O_[tpi] == O_[tpi] and O_[tpi] <= SHORT_EXIT_OI):
                    sh = 0
        else:
            oi_ok = (O_[tpi] == O_[tpi] and O_[tpi] >= P["short_enter_oi"]
                     and (not P["short_require_oi_chg"] or (dO[tpi] == dO[tpi] and dO[tpi] > 0)))
            if blk_[tpi] and (L_[tpi] == L_[tpi] and L_[tpi] >= P["short_enter_lsr"]) and oi_ok:
                gated = ((a == a and a >= P["short_atr_max"])
                         or (b25[tpi] == b25[tpi] and b25[tpi] > P["short_btc_ret24_max"])
                         or (bm[tpi] == bm[tpi] and bm[tpi] > P["short_btc_ma_max"]))
                if not gated:
                    sh = 1; sh_p = C_[tpi]; sh_a = a
        if sn == 1:
            if C_[tpi] < sn_lo:
                sn_lo = C_[tpi]
            if sn_p == sn_p and sn_a == sn_a and (C_[tpi] - sn_p) / sn_p >= P["new_atr_mult"] * sn_a:
                sn = 0
            elif L_[tpi] == L_[tpi] and L_[tpi] <= P["new_exit_lsr"]:
                _bk = float(P["short_bounce_k"])
                if _bk <= 0.0:
                    sn = 0
                elif sn_lo == sn_lo and sn_a == sn_a and (C_[tpi] - sn_lo) / sn_lo >= _bk * sn_a:
                    sn = 0
        else:
            _cnt = _cnt + 1 if (L_[tpi] == L_[tpi] and L_[tpi] >= P["new_enter_lsr"]) else 0
            _oi_ok = True
            if float(P["new_require_oi"]) > 0.5:
                _oi_ok = (O_[tpi] == O_[tpi] and O_[tpi] >= float(P["new_oi_min"]))
            if float(P["new_require_oi_chg"]) > 0.5:
                _oi_ok = _oi_ok and (dO[tpi] == dO[tpi] and dO[tpi] > 0)
            _tb2_ok = (TB_[tpi] == TB_[tpi] and TB_[tpi] >= float(P["short_tbr_min"]))
            if int(P["short_ma_gate"]) > 0:
                _tb2_ok = _tb2_ok and (MA21_[tpi] == MA21_[tpi] and C_[tpi] < MA21_[tpi])
            _tp_ok = (TP_[tpi] == TP_[tpi] and TP_[tpi] <= float(P["short_top_max"]))
            _dw_ok = (_cnt >= _dwell) if _dwell > 0 else True
            if int(P["short_dwell_regime"]) > 0 and _dwell > 0:
                # 跌市（btc_ma <= 0）不要求等待
                if bm[tpi] == bm[tpi] and bm[tpi] <= 0.0:
                    _dw_ok = True
            if int(P["short_btc_gate"]) > 0:
                _tb2_ok = _tb2_ok and (bm[tpi] == bm[tpi] and bm[tpi] < 0.0)
            if (blk_[tpi] and _oi_ok and _tb2_ok and _tp_ok and _dw_ok
                    and L_[tpi] == L_[tpi] and L_[tpi] >= P["new_enter_lsr"]):
                sn = 1; sn_p = C_[tpi]; sn_a = a; sn_lo = C_[tpi]
        s = sh
        if mode == 1:
            s = sn
        elif mode == 2:
            s = 1 if (sh == 1 or sn == 1) else 0
        x[tpi] = lo - s
    return x


def _st_series(d):
    c = d["close"]
    ma7 = c.rolling(7).mean(); ma21 = c.rolling(21).mean(); ma60 = c.rolling(60).mean()
    st = pd.Series(2, index=c.index, dtype=int)
    st[(ma7 > ma21) & (ma21 > ma60)] = 0
    st[(ma7 < ma21) & (ma21 < ma60)] = 1
    st[c.isna() | ma60.isna()] = 2
    return st


def _vol_scale(b, vol_win, lo, hi):
    """Causal scale k(t) = clip(ref / vol60, lo, hi), ref = expanding median of vol60.

    Daily UTC aggregation of the equal-weight 4h basket; both vol and ref use only
    complete days strictly before the bar's day (shift 1).
    """
    cl = b.pivot_table(index="time", columns="ts_code", values="close", aggfunc="last").sort_index()
    r4 = cl.pct_change()
    basket = r4.mean(axis=1)
    day = basket.index.floor("D")
    d = basket.groupby(day).apply(lambda x: float(np.prod(1.0 + x.dropna()) - 1.0))
    d.index = pd.to_datetime(d.index)
    vol = d.rolling(int(vol_win), min_periods=20).std()
    ref = vol.expanding(min_periods=120).median()
    k = (ref / vol).clip(lo, hi)
    k = k.shift(1)
    k.index = k.index + pd.Timedelta(days=1)
    return k


def _pool_selfcheck(ACT, n_act, strict):
    """活跃数自检（v1 的静默失效就是"算了掩码却没用"，必须变成红）。

    恒做两件事（不论 strict）：
      - 打印活跃数分布（各档根数 / 不足 n_act 的占比 / 首个成熟 bar），不许静默；
      - 三条 fail-closed 硬判据：① 活跃数不得超过 n_act（浮池上限失效 = v1 那个毛病）；
        ② 成熟后不得出现空池；③ 首根成熟 bar 之后不存在"超过上限"。
    strict>0 时再加一条**设计判据**：成熟后每一根都必须恰好 n_act 个（= 设计上"恒 10 币"）。
    """
    cnt = ACT.sum(axis=1)
    v = cnt.to_numpy(int)
    if len(v) == 0:
        raise RuntimeError("活跃池自检失败：池为空")
    if int(v.max()) > n_act:
        raise RuntimeError("活跃池自检失败：活跃标的数最大 %d > 上限 %d（浮池上限失效）"
                           % (int(v.max()), n_act))
    hit = np.flatnonzero(v == n_act)
    if len(hit) == 0:
        print("[pool][warn] 全期没有一根 bar 凑满 %d 个活跃标的（最大 %d）—— 浮池闸过严，"
              "按'不超上限'继续（不是缺陷，但要看见）" % (n_act, int(v.max())))
        return cnt
    i0 = int(hit[0])
    tail = v[i0:]
    if int(tail.min()) == 0:
        raise RuntimeError("活跃池自检失败：%s 之后出现空池" % str(cnt.index[i0])[:19])
    dist = {}
    for x in tail:
        dist[int(x)] = dist.get(int(x), 0) + 1
    short = sum(c for k, c in dist.items() if k < n_act)
    print("[pool] %s 起 %d 根 bar 的活跃数分布：%s；不足 %d 的 %d 根（%.1f%%）；"
          "此前 %d 根为 ER 未成熟期（活跃 %s）"
          % (str(cnt.index[i0])[:19], len(tail),
             " ".join("%d个=%d" % (k, dist[k]) for k in sorted(dist)),
             n_act, short, 100.0 * short / max(1, len(tail)), i0,
             sorted({int(x) for x in v[:i0]}) or "-"))
    bad = np.flatnonzero(tail != n_act)
    if strict and len(bad) > 0:
        j = i0 + int(bad[0])
        raise RuntimeError("活跃池自检失败（strict）：%s 起第 %d 根 bar 活跃标的数 = %d"
                           "（应恒为 %d）；首个异常时刻 %s"
                           % (cnt.index[i0], j - i0 + 1, int(v[j]), n_act, cnt.index[j]))
    return cnt

VT_CORE = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT",
           "DOGEUSDT", "ADAUSDT", "LINKUSDT", "NEARUSDT", "ZECUSDT"]


def _edge_scores(P, lookback, every_m=3.0):
    """每个刷新点、每个标的的 edge 评分（与 _selections 同口径，但把分数留下来）。"""
    every = max(1, int(round(float(every_m))))
    rdates = []
    for y in range(2021, 2028):
        for mo in range(1, 13):
            if (y * 12 + mo) % every == (2022 * 12 + 1) % every:
                rdates.append("%04d-%02d-01" % (y, mo))
    out = {}
    for q in rdates:
        t0 = pd.to_datetime(q)
        sc = {}
        for s in SYMS:
            if s not in P:
                continue
            v = _edge_score(P[s], t0, lookback)
            if v == v:
                sc[s] = v
        if sc:
            out[t0] = sc
    return out


def _pool_rot_edge(b, idx, scores, n_float, edge_min, cand_mask=None):
    """按 edge 评分选浮动 5 槽（季度刷新）。固定 5 恒在。"""
    cols = [s for s in SYMS if s in set(b["ts_code"].unique())]
    t0s = sorted(scores.keys())
    arr = np.zeros((len(idx), len(cols)), dtype=bool)
    pos = {s: i for i, s in enumerate(cols)}
    for k, t0 in enumerate(t0s):
        lo = t0
        hi = t0s[k + 1] if k + 1 < len(t0s) else None
        m = (idx >= lo) if hi is None else ((idx >= lo) & (idx < hi))
        if not m.any():
            continue
        sc = scores[t0]
        cands = [(v, s) for s, v in sc.items() if s not in FIXED5 and v > edge_min]
        cands.sort(reverse=True)
        pick = [s for v, s in cands[:int(n_float)]]
        row = np.zeros(len(cols), dtype=bool)
        for s in FIXED5:
            if s in pos:
                row[pos[s]] = True
        for s in pick:
            if s in pos:
                row[pos[s]] = True
        arr[m] = row
    first = t0s[0]
    pre = idx < first
    if pre.any():
        arr[pre] = arr[np.argmax(idx >= first)]
    df = pd.DataFrame(arr, index=idx, columns=cols)
    print("[edge] 浮动槽按 edge 选：%d 个刷新点" % len(t0s))
    return df.reindex(columns=SYMS).fillna(False).astype(bool)


def _cand_roll(b, idx, n_cand, win_bars, min_bars, every_m=3.0):
    """层 1：按**季度**滚动刷新备选池（PIT，只用刷新日之前的数据）。

    返回 (time x symbol) 布尔帧：该 bar 所属季度里，这个标的是否在备选池内。
    刷新点 = _QDATES（2022-01 起的季初）；首个刷新点之前用**第一个可算出的**季度集合
    （预热段如此，真实回测起点 2024-01 已远超第一个刷新点）。
    """
    qv = b.pivot_table(index="time", columns="ts_code", values="qv20", aggfunc="last").sort_index()
    qv = qv.reindex(idx).sort_index()
    cols = [s for s in SYMS if s in qv.columns]
    sets = {}
    every = max(1, int(round(float(every_m))))
    rdates = []
    for y in range(2021, 2028):
        for mo in range(1, 13):
            if (y * 12 + mo) % every == (2022 * 12 + 1) % every:
                rdates.append("%04d-%02d-01" % (y, mo))
    for q in rdates:
        t0 = pd.to_datetime(q)
        w = qv[(qv.index < t0) & (qv.index >= t0 - pd.Timedelta(days=1) * 0)]
        w = qv[qv.index < t0].tail(int(win_bars))
        if len(w) == 0:
            continue
        adv = w.mean()
        have = w.notna().sum()
        ok = adv.notna() & (have >= min_bars)
        if int(ok.sum()) < n_cand:
            continue
        top = adv[ok].sort_values(ascending=False).head(int(n_cand))
        sets[t0] = set(top.index)
    if not sets:
        raise RuntimeError("备选池滚动刷新失败：没有任何一个季度凑得出 %d 只" % n_cand)
    t0s = sorted(sets.keys())
    out = np.zeros((len(idx), len(cols)), dtype=bool)
    for k, t0 in enumerate(t0s):
        lo = t0
        hi = t0s[k + 1] if k + 1 < len(t0s) else None
        m = (idx >= lo) if hi is None else ((idx >= lo) & (idx < hi))
        if not m.any():
            continue
        mem = sets[t0]
        row = np.array([c in mem for c in cols], dtype=bool)
        out[m] = row
    # 首个刷新点之前：用第一个季度的集合（预热段，不产生交易）
    first = t0s[0]
    pre = idx < first
    if pre.any():
        row = np.array([c in sets[first] for c in cols], dtype=bool)
        out[pre] = row
    df = pd.DataFrame(out, index=idx, columns=cols)
    print("[cand] 备选池季度刷新：%d 个刷新点，各季有效标的数 %s"
          % (len(t0s), [len(sets[t]) for t in t0s]))
    return df.reindex(columns=SYMS).fillna(False).astype(bool)


def _pool_rot_qv(b, idx, enter_rank, exit_rank, margin, qv_min, cand_mask=None):
    """成交额名次型浮动池（PIT，只用当根及之前的 qv20）。

    规则（事件驱动、不看日历）：
      - 在位者只要 qv20 名次不跌出 exit_rank 就留着（滞回）；
      - 有空位 ⇒ 由名次 <= enter_rank 的候选按名次补上；
      - 满员时**可被替换**：某候选 qv20 >= margin x 最差在位者的 qv20（且名次 <= enter_rank）就顶掉它。
    qv20 是引擎给的 20 根均成交额（4h 网格 = 3.3 天），反应快但吵 ⇒ 用 margin 压换手。
    """
    qv = b.pivot_table(index="time", columns="ts_code", values="qv20", aggfunc="last")
    QV = qv.reindex(idx).sort_index()
    allc = [s for s in SYMS if s in QV.columns]
    # 名次只在**候选**里排（固定 5 名不参与排序，否则 rank<=5 全被它们占满 —— 实测踩过）
    cols = [s for s in allc if s not in FIXED5]
    Q = QV[cols].to_numpy(float)
    n_c = Q.shape[1]
    ordr = np.argsort(-np.nan_to_num(Q, nan=-1.0), axis=1)
    rk = np.empty_like(ordr)
    np.put_along_axis(rk, ordr, np.arange(n_c)[None, :].repeat(Q.shape[0], 0), axis=1)
    rk = rk + 1.0
    rk[~np.isfinite(Q)] = 1e9
    pos = {s: i for i, s in enumerate(cols)}
    cand_idx = [pos[s] for s in CAND if s in pos]
    n = Q.shape[0]
    act = np.zeros((n, len(cols)), dtype=bool)
    cur = []
    CM = None
    if cand_mask is not None:
        CM = cand_mask.reindex(index=idx, columns=cols).fillna(False).to_numpy(bool)
    for ti in range(n):
        fin = np.isfinite(Q[ti]) & (Q[ti] >= qv_min)
        if CM is not None:
            base = CM[ti]
            pool_j = np.flatnonzero(base & fin)
            ordr2 = pool_j[np.argsort(-Q[ti, pool_j])]
            rk_row = np.full(Q.shape[1], 1e9)
            rk_row[ordr2] = np.arange(1, len(ordr2) + 1, dtype=float)
            ok = base & fin
        else:
            rk_row = rk[ti]
            ok = fin
        cur = [j for j in cur if ok[j] and rk_row[j] <= exit_rank]
        if len(cur) < FLOAT_N:
            cand = sorted([j for j in cand_idx if ok[j] and j not in cur and rk_row[j] <= enter_rank],
                          key=lambda j: rk_row[j])
            cur = cur + cand[:FLOAT_N - len(cur)]
        elif cur:
            worst = min(cur, key=lambda j: Q[ti, j])
            cand = sorted([j for j in cand_idx if ok[j] and j not in cur and rk_row[j] <= enter_rank],
                          key=lambda j: -Q[ti, j])
            if cand and Q[ti, cand[0]] >= margin * Q[ti, worst]:
                cur = [j for j in cur if j != worst] + [cand[0]]
        row = np.zeros(len(cols), dtype=bool)
        for j in cur:
            row[j] = True
        act[ti] = row
    base = pd.DataFrame(act, index=idx, columns=cols)
    for s5 in FIXED5:
        if s5 in allc:
            base[s5] = True
    return base[[c for c in allc]]


def _pool_rot(b, idx, er_win, er_enter, er_exit, qv_min, fill=0.0):
    """Event-driven floating-pool rotation. Returns wide bool frame over idx."""
    cl = b.pivot_table(index="time", columns="ts_code", values="close", aggfunc="last")
    qv = b.pivot_table(index="time", columns="ts_code", values="qv20", aggfunc="last")
    cl = cl.reindex(idx).sort_index()
    qv = qv.reindex(idx).sort_index().ffill()
    w = int(er_win)
    net = (cl - cl.shift(w)).abs()
    path = cl.diff().abs().rolling(w).sum()
    ER = (net / path).reindex(idx)
    QV = qv.reindex(idx)
    cols = [s for s in SYMS if s in ER.columns]
    ERv = ER[cols].to_numpy(float)
    QVv = QV[cols].to_numpy(float)
    pos = {s: i for i, s in enumerate(cols)}
    cand_idx = [pos[s] for s in CAND if s in pos]
    # 🔴 DEF-20261206-02（2026-12-06）：`_pool_rot` 里这两个名字原先**没定义**
    #    （`fixed_idx` 全文件从未定义；`allc` 只是 `_pool_rot_qv` 的局部变量，这里不可见）
    #    ⇒ 一进入 `FLOAT_N` 分支就 NameError。只补作用域内的定义，**不改池语义**。
    fixed_idx = [pos[s] for s in FIXED5 if s in pos]
    allc = [s for s in SYMS if s in cl.columns]
    n = ERv.shape[0]
    act = np.zeros((n, len(cols)), dtype=bool)
    cur = []
    for ti in range(n):
        if cur:
            cur = [j for j in cur if ERv[ti, j] == ERv[ti, j] and ERv[ti, j] >= er_exit]
        if len(cur) < FLOAT_N:
            have = set(cur) | set(fixed_idx)
            cand = [j for j in cand_idx if j not in have
                    and QVv[ti, j] == QVv[ti, j] and QVv[ti, j] >= qv_min
                    and ERv[ti, j] == ERv[ti, j] and ERv[ti, j] >= er_enter]
            cand.sort(key=lambda j: -ERv[ti, j])
            cur = cur + cand[:FLOAT_N - len(cur)]
        if fill > 0 and len(cur) < FLOAT_N:
            # pool_fill：浮池补满 —— 不足时按 ER 从高到低补，可以低于 er_enter
            # （只保留流动性闸；用来回答"到底该不交易，还是该退化到相对最强"）
            have = set(cur) | set(fixed_idx)
            cand2 = [j for j in cand_idx if j not in have
                     and QVv[ti, j] == QVv[ti, j] and QVv[ti, j] >= qv_min
                     and ERv[ti, j] == ERv[ti, j]]
            cand2.sort(key=lambda j: -ERv[ti, j])
            cur = cur + cand2[:FLOAT_N - len(cur)]
        row = np.zeros(len(cols), dtype=bool)
        for j in cur:
            row[j] = True
        act[ti] = row
    base = pd.DataFrame(act, index=idx, columns=cols)
    for s5 in FIXED5:
        if s5 in allc:
            base[s5] = True
    return base[[c for c in allc]]


def _lit(value):
    """参数值 → SQL 字面量。`NAME_M1` 标签由 `_render` 取 `int(value) - 1`（窗口长度 → PRECEDING 数）。"""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(float(value))
    text = str(value).strip()
    # 本文件唯一的字符串参数是日期（trade_start / sh_signal_from）：统一渲染成 `YYYY-MM-DD`
    if len(text) == 8 and text.isdigit():
        return text[:4] + "-" + text[4:6] + "-" + text[6:]
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        return text
    raise ValueError("参数值不是可渲染的字面量（只支持 bool/int/float/日期）：" + repr(value))


def _render(template, params):
    """把 SQL 模板里的 `__TAG__` 全部替换成 `CONFIG["params"][tag.lower()]`。

    * `__<NAME>__`    → 参数原值；
    * `__<NAME>_M1__` → `int(值) - 1`（窗口"长度 N 根" ↔ `ROWS BETWEEN N-1 PRECEDING`）。
    末尾**残留任何 `__` 即报错**（fail-closed：拼错标签不会静默失效）。
    """
    out = template
    for key, value in params.items():
        tag = "__" + str(key).upper() + "__"
        if tag in out:
            out = out.replace(tag, _lit(value))
        tag_m1 = "__" + str(key).upper() + "_M1__"
        if tag_m1 in out:
            out = out.replace(tag_m1, str(int(value) - 1))
    if "__" in out:
        raise ValueError("SQL 模板里还有未替换的占位符（拼错标签 / 参数未声明）")
    return out


# ───────────────────────── 腿开关（四腿独立；缺省全开 = 现状）─────────────────────────
#: 键名固定；`_render` 由它渲染 SQL 里的 `__LEG_*_ON__`（→ `TRUE` / `FALSE`）。
_LEG_ON_KEYS = ("leg_sh_on", "leg_lb_on", "leg_pn_on", "leg_ub_on")


def _leg_flags(params):
    """把 4 个腿开关归一成严格 `bool`，并拦「四腿全关」（= 空策略，必须 fail-closed）。

    * 只接受 JSON `true`/`false`（渲染成 `TRUE`/`FALSE`）与 `0`/`1`（命令行敲数字的宽容）；
      其它类型/值 → `ValueError`：拼错的开关**不许**静默变成"关"，也不许变成一条编译不过的 SQL。
    * 四腿全关 → `ValueError`：空策略没有语义。异常从 `signals()` 抛出 ⇒ `runner` 包成 `BadArgs`
      ⇒ CLI rc=2（bad_args），**不会**退化成"静默跑出空决策"。
    """
    flags = {}
    for key in _LEG_ON_KEYS:
        value = params[key]
        if isinstance(value, bool):
            flags[key] = value
        elif isinstance(value, int) and value in (0, 1):
            flags[key] = bool(value)
        else:
            raise ValueError(f"CONFIG.params[{key!r}] 只接受 true/false（或 0/1），得到 {value!r}")
    if not any(flags.values()):
        raise ValueError(
            "四腿全关 = 空策略：leg_sh_on / leg_lb_on / leg_pn_on / leg_ub_on 至少留一条为 true"
            "（本策略是四腿组合，全关没有语义 ⇒ 拒绝执行）")
    return flags


# ───────────────────────── 信号 SQL（唯一一份；参数由 _render 注入）─────────────────────────
SQL_TEMPLATE = """WITH
    -- 15m 栅格迁移层：把 15m bar 精确重采样成 4h bar（实测 OHLCV 逐位相同 10440/10440）
    b4 AS (
      SELECT ts_code,
             time_bucket(INTERVAL '__GRID_HOURS__ hours', time) AS time,
             arg_min(open, time)   AS open,
             max(high)             AS high,
             min(low)              AS low,
             arg_max(close, time)  AS close,
             sum(vol)              AS vol,
             sum(amount)           AS amount,
             arg_max(funding_3d, time) AS funding_3d
      FROM bars
      GROUP BY ts_code, time_bucket(INTERVAL '__GRID_HOURS__ hours', time)
    ),
    -- ═══ 腿「sh」 ← crypto_bear_rally_fade_4h.py@a14cdf528c8498a3（跨腿 prio=-1000.0）
    --     槽位预算：版本B 由调度层 sh_frac × sh_lev 给出（腿内不再输出仓位列）
     sh_s AS (
WITH b0 AS (
      SELECT ts_code, time, open, high, low, close, amount,
             row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn0
      FROM b4
    ), boff AS (
      SELECT ts_code, count(*) AS n0 FROM b0
      WHERE time < TIMESTAMP '2023-09-20 00:00:00' GROUP BY ts_code
    ), b AS (
      SELECT b0.ts_code, b0.time, b0.open, b0.high, b0.low, b0.close, b0.amount,
             b0.rn0 - coalesce(boff.n0, 0) AS rn
      FROM b0 LEFT JOIN boff ON boff.ts_code = b0.ts_code
    ), f1 AS (
      SELECT ts_code, time, open, close, rn, amount,
             avg(close) OVER (PARTITION BY ts_code ORDER BY rn
                              ROWS BETWEEN __SH_MA_WIN_M1__ PRECEDING AND CURRENT ROW) AS ma_t,
             close / lag(close, __SH_MOM_BARS__) OVER (PARTITION BY ts_code ORDER BY rn) - 1.0 AS ret5,
             count(*) OVER (PARTITION BY ts_code) AS n_bars,
             avg(amount) OVER (PARTITION BY ts_code ORDER BY rn
                                    ROWS BETWEEN __SH_QV_WIN_M1__ PRECEDING AND CURRENT ROW) * __SH_QV_BARS_PER_DAY__ AS qv20
      FROM b
    ), g AS (
      -- 原设计里的 atr20 / atr_base（ATR 自适应定仓）恒不生效（`0 > 0`）且该列被调度层覆盖 ⇒ 已删
      SELECT ts_code, time, open, close, rn, amount, qv20, ma_t, ret5, n_bars,
             CASE WHEN ret5 >= __SH_RALLY_TH__ AND close < ma_t AND qv20 >= __SH_QV_MIN__ AND rn >= __SH_MIN_RN__ THEN 1 ELSE 0 END AS trig
      FROM f1
      WHERE ma_t IS NOT NULL AND ret5 IS NOT NULL AND qv20 IS NOT NULL
    ), ent AS (
      -- 原 `day_rank`（当日名次）+ `WHERE day_rank <= 999999` 是 compose 残留：名次无人读、上限恒真 ⇒ 已删
      SELECT g.ts_code, g.rn AS ev_rn, g.ret5 AS ev_ret5, n.open AS entry_px
      FROM g JOIN g AS n ON n.ts_code = g.ts_code AND n.rn = g.rn + 1
      WHERE g.trig = 1
    ), path AS (
      SELECT e.ts_code, e.ev_rn, e.entry_px, p.rn, p.close
      FROM ent e JOIN g p ON p.ts_code = e.ts_code AND p.rn BETWEEN e.ev_rn + 1 AND e.ev_rn + __SH_HOLD_BARS__
    ), ex AS (
      -- 出口：① 9% 价格目标  ② 20% adverse 止损
      --（原第三条 `0.0 > 0 AND …` 的 ATR 目标项恒假 ⇒ 已删）
      SELECT ts_code, ev_rn, min(rn) AS exit_rn
      FROM path
      WHERE close <= entry_px * (1.0 - __SH_TARGET__)
         OR close >= entry_px * (1.0 + __SH_STOP__)
      GROUP BY ts_code, ev_rn
    ), span AS (
      SELECT e.ts_code, e.ev_rn, e.ev_ret5,
             least(coalesce(x.exit_rn, e.ev_rn + __SH_HOLD_BARS__), e.ev_rn + __SH_HOLD_BARS__) AS end_rn
      FROM ent e LEFT JOIN ex x ON x.ts_code = e.ts_code AND x.ev_rn = e.ev_rn
    ), cover AS (
      SELECT s.ts_code, p.rn, max(s.ev_ret5) AS ev_ret5
      FROM span s JOIN g p ON p.ts_code = s.ts_code AND p.rn >= s.ev_rn AND p.rn < s.end_rn
      GROUP BY s.ts_code, p.rn
    )
    SELECT g.ts_code, g.time,
           CAST(CASE WHEN g.time >= TIMESTAMP '__SH_SIGNAL_FROM__' AND c.rn IS NOT NULL THEN -1 ELSE 0 END AS INTEGER) AS signal,
           -coalesce(c.ev_ret5, 0.0) AS prio,
           -- 流动性分档乘数：乘在**保证金 frac** 上（缺省 sh_liq_mult = 1.0 ⇒ 恒 1.0，与重构前完全一致）
           CASE WHEN g.qv20 >= __SH_LIQ_QV_TH__ THEN __SH_LIQ_MULT__ ELSE 1.0 END AS liq_mult
    FROM g LEFT JOIN cover c ON c.ts_code = g.ts_code AND c.rn = g.rn
    ORDER BY g.time, g.ts_code
    )
    -- ═══ 腿「lb」 ← crypto_boll_lb_4h.py@544a733eff9134e2（跨腿 prio=-100.0）
    , lb_s AS (
WITH base AS (
      SELECT ts_code, time, open, close, funding_3d,
             row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn,
             avg(close) OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN __LB_WIN_M1__ PRECEDING AND CURRENT ROW) AS ma20,
             stddev_samp(close) OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN __LB_WIN_M1__ PRECEDING AND CURRENT ROW) AS sd20
      FROM b4
    ), r AS (
      SELECT ts_code, time, open, close, rn, ma20, funding_3d,
             (ma20 - __LB_SD_MULT__ * sd20) / NULLIF(close, 0) AS ratio
      FROM base WHERE ma20 IS NOT NULL AND sd20 IS NOT NULL
    ), t AS (
      -- ⚠️ 拥挤度闸（lb_funding_max=0.0008，r4b 的 leg_params 覆盖值）**逐字保留** ——
      --    第一版我漏了它，惰性对照立刻判红（+2729.43% vs 基准 +2912.29%，682,726 vs 686,192 边沿）。
      SELECT ts_code, time, close, rn, ma20, ratio,
             CASE WHEN ratio >= __LB_RATIO_MIN__ AND funding_3d IS NOT NULL AND funding_3d <= __LB_FUNDING_MAX__ THEN 1 ELSE 0 END AS trig
      FROM r
    ), h AS (
      SELECT ts_code, time, close, rn, ratio, trig,
             CASE WHEN close >= ma20 THEN 1 ELSE 0 END AS back_above
      FROM t
    ), st AS (
      SELECT *,
             max(CASE WHEN trig = 1 THEN rn END) OVER w AS last_trig_rn,
             max(CASE WHEN trig = 1 THEN time END) OVER w AS last_trig,
             max(CASE WHEN back_above = 1 THEN time END) OVER w AS last_back
      FROM h
      WINDOW w AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
    ), ep AS (
      -- 本游程开仓价 = 「最近一次触发」的**下一根开盘**（与引擎 next_open 成交同价）
      SELECT s.ts_code, s.time, s.close, s.rn, s.ratio,
             s.last_trig_rn, s.last_trig, s.last_back, b.open AS entry_px
      FROM st s LEFT JOIN (SELECT ts_code, rn, open FROM base) b
        ON b.ts_code = s.ts_code AND b.rn = s.last_trig_rn + 1
    ), sb AS (
      -- ★ 本阶段的**唯一结构改动**：给 lb 腿加"adverse 价格止损"出口（收盘价判定，与引擎 next_open 成交一致）
      SELECT *,
             CASE WHEN entry_px IS NOT NULL AND rn > last_trig_rn AND entry_px > 0
                   AND close <= entry_px * (1.0 - __LB_STOP__) THEN 1 ELSE 0 END AS stop_hit
      FROM ep
    ), sx AS (
      SELECT *,
             max(CASE WHEN stop_hit = 1 THEN time END) OVER w AS last_stop
      FROM sb
      WINDOW w AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
    ), k AS (
      SELECT *, (last_trig IS NOT NULL
                 AND (last_back IS NULL OR last_trig > last_back)
                 AND (last_stop IS NULL OR last_trig > last_stop)) AS held
      FROM sx WHERE time >= TIMESTAMP '__TRADE_START__'
    )
    SELECT ts_code, time, CASE WHEN held THEN 1 ELSE 0 END AS signal,
           ratio AS prio
    FROM k
    ORDER BY time, ts_code
    )
    -- ═══ 腿「panic」 ← crypto_panic_4h.py@949fce4d50618e90（跨腿 prio=0.0）
    , panic_s AS (
WITH RECURSIVE b AS (
      SELECT ts_code, time, open, high, low, close, vol,
             row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn
      FROM b4
    ), y AS (
      SELECT ts_code, time, close, rn, vol,
             close/lag(close,1) OVER (PARTITION BY ts_code ORDER BY time) - 1 AS r1,
             close/lag(close,3) OVER (PARTITION BY ts_code ORDER BY time) - 1 AS r3
      FROM b
    ), x AS (
      SELECT ts_code, time, close, rn, r1, r3,
             stddev_samp(r1) OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN __PN_SIG_WIN_M1__ PRECEDING AND CURRENT ROW) AS sig,
             vol/avg(vol) OVER (PARTITION BY ts_code ORDER BY time ROWS BETWEEN __PN_VOL_WIN_M1__ PRECEDING AND CURRENT ROW) AS volr
      FROM y
    ), ev AS (
      SELECT ts_code, time AS t0, rn AS r0, sig,
             (CASE WHEN r1 <= __PN_R1_TH__ THEN __PN_SEVERE_MULT__ ELSE 1.0 END * ABS(COALESCE(r3, r1))) AS prio
      FROM x
      -- `volr >= 0.0` 直白化：volr = vol/avg(vol) 非负 ⇒ 原写法真正过滤的是 NULL（0/0 或空分母）
      WHERE r1 IS NOT NULL AND time >= TIMESTAMP '__TRADE_START__' AND ((r1 <= __PN_R1_TH__) OR (r3 <= __PN_R3_TH__)) AND volr IS NOT NULL

    ), plan0 AS (
      SELECT ts_code, t0, r0, sig, prio,
             row_number() OVER (PARTITION BY ts_code ORDER BY t0) AS k
      FROM ev
    ), plan AS (
      -- 阶段7：panic 腿的 adverse 价格止损（持有期内 close <= 入场x(1-stop) 即出场；entry=次根开盘）
      -- ⚠️ 止损扫描深度 = 硬编码 3 根（与 pn_hold_bars 缺省 3 配套）；改 pn_hold_bars 必须同步这 3 个 CASE
      SELECT p.ts_code, p.t0, p.sig, p.prio, p.k, po.open AS entry_px,
             least(coalesce(
               CASE WHEN __PN_STOP__ > 0 AND po.open > 0 AND pb1.close <= po.open * (1.0 - __PN_STOP__) THEN p.r0 + 1 END,
               CASE WHEN __PN_STOP__ > 0 AND po.open > 0 AND pb2.close <= po.open * (1.0 - __PN_STOP__) THEN p.r0 + 2 END,
               CASE WHEN __PN_STOP__ > 0 AND po.open > 0 AND pb3.close <= po.open * (1.0 - __PN_STOP__) THEN p.r0 + 3 END,
               p.r0 + __PN_HOLD_BARS__), p.r0 + __PN_HOLD_BARS__) AS r_exit
      FROM plan0 p
      LEFT JOIN b AS po ON po.ts_code = p.ts_code AND po.rn = p.r0 + 1
      LEFT JOIN b AS pb1 ON pb1.ts_code = p.ts_code AND pb1.rn = p.r0 + 1
      LEFT JOIN b AS pb2 ON pb2.ts_code = p.ts_code AND pb2.rn = p.r0 + 2
      LEFT JOIN b AS pb3 ON pb3.ts_code = p.ts_code AND pb3.rn = p.r0 + 3
    ), plan2 AS (
      SELECT p.ts_code, p.t0, p.sig, p.prio, p.r_exit, p.k, x2.time AS t_exit
      FROM plan p LEFT JOIN x x2 ON x2.ts_code = p.ts_code AND x2.rn = p.r_exit
    ), walk AS (
      SELECT ts_code, k, t0, r_exit, t_exit, t_exit AS last_exit, sig, prio, TRUE AS kept
      FROM plan2 WHERE k = 1
      UNION ALL
      SELECT n.ts_code, n.k, n.t0, n.r_exit, n.t_exit,
             CASE WHEN n.t0 > w.last_exit THEN n.t_exit ELSE w.last_exit END,
             n.sig, n.prio, (n.t0 > w.last_exit)
      FROM walk w JOIN plan2 n ON n.ts_code = w.ts_code AND n.k = w.k + 1
    ), kept AS (SELECT ts_code, t0, t_exit, sig, prio FROM walk WHERE kept),
    raw AS (
      -- 腿内逆 σ 定仓（0.06×LEAST(2,GREATEST(.5,.04/sig))）从未被调度层读取 ⇒ 已删（sig 保留为诊断量）
      SELECT ts_code, t0 AS time, 1 AS signal, prio FROM kept
      UNION ALL
      SELECT ts_code, t_exit AS time, 0 AS signal, prio FROM kept
    ), ranked AS (
      SELECT *, row_number() OVER (PARTITION BY time, signal ORDER BY prio DESC, ts_code) AS ord FROM raw
    )
    SELECT ts_code, time, signal, prio FROM ranked
    WHERE signal = 0 OR ord <= __PN_RANK_CAP__
    ORDER BY time, ts_code
    )
    -- ═══ 腿「ub」 ← crypto_boll_ub_4h_v2.py@39f1a586006834e1（跨腿 prio=100.0）
    , ub_s AS (
WITH base AS (
      SELECT ts_code, time, open, high, low, close, amount,
             avg(close)         OVER wb  AS ma_b,
             stddev_samp(close) OVER wb  AS sd_b,
             avg(close)         OVER w50 AS ma50,
             avg(amount)        OVER w60 AS amt_lb
      FROM b4
      WINDOW wb  AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN __UB_BOLL_WIN_M1__ PRECEDING AND CURRENT ROW),
             w50 AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN __UB_MA_WIN_M1__ PRECEDING AND CURRENT ROW),
             w60 AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN __UB_AMT_WIN_M1__ PRECEDING AND CURRENT ROW)
    ), mk AS (
      SELECT *, avg(CASE WHEN ma50 IS NOT NULL AND close > ma50 THEN 1.0 ELSE 0.0 END)
                   OVER (PARTITION BY time) AS breadth
      FROM base
    ), sg AS (
      -- 原 `(3.0 <= 0 OR …)` 前的恒假项已删；**但这个流动性闸本来是活的**（本根成交额 ≥ k×均值）
      SELECT *, CASE WHEN ma_b IS NOT NULL AND sd_b IS NOT NULL AND close > 0
                      AND (ma_b + __UB_BOLL_K__ * sd_b) / close <= __UB_RATIO_MAX__
                      AND (amt_lb IS NULL OR amount >= __UB_AMT_MULT__ * amt_lb)
                 THEN 1 ELSE 0 END AS trig
      FROM mk
    ), en AS (
      -- 原 `(0.2 <= 0 OR breadth >= 0.2)` 的恒假项已删；市场宽度闸**是活的**
      SELECT *, CASE WHEN trig = 1
                      AND coalesce(lag(trig) OVER (PARTITION BY ts_code ORDER BY time), 0) = 0
                      AND breadth >= __UB_BREADTH_MIN__
                 THEN 1 ELSE 0 END AS entry,
               row_number() OVER (PARTITION BY ts_code ORDER BY time) AS rn,
               lead(open)     OVER (PARTITION BY ts_code ORDER BY time) AS next_open
      FROM sg
    ), st AS (
      SELECT *,
             max(CASE WHEN entry = 1 THEN rn   END) OVER wrun AS last_entry_rn,
             max(CASE WHEN entry = 1 THEN time END) OVER wrun AS last_entry_t
      FROM en
      WINDOW wrun AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
    ), px AS (
      SELECT s.*, e.next_open AS entry_px
      FROM st s LEFT JOIN en e ON e.ts_code = s.ts_code AND e.rn = s.last_entry_rn
    ), ex AS (
      -- 出口：① 回落到中轨 ② 满 N 根  ③ adverse 止损
      --（原 `0 = 1 AND … close <= hi_n*(1-0.08)` 的 8% 移动止盈项恒假 ⇒ 已删，连带 hi_n / wt 窗口）
      SELECT *,
             CASE WHEN last_entry_rn IS NOT NULL
                   AND rn > last_entry_rn
                   AND (   (ma_b IS NOT NULL AND close < ma_b)
                        OR ((rn - last_entry_rn) >= __UB_HOLD_BARS__)
                        OR (__UB_STOP__ > 0 AND entry_px IS NOT NULL AND close <= entry_px * (1 - __UB_STOP__)) )
                  THEN time END AS exit_t
      FROM px
    ), lst AS (
      SELECT *,
             max(exit_t) OVER wprev AS last_exit
      FROM ex
      WINDOW wprev AS (PARTITION BY ts_code ORDER BY time ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING)
    ), kk AS (
      SELECT * FROM lst WHERE time >= TIMESTAMP '__TRADE_START__'
    )
    SELECT ts_code, time,
           CASE WHEN last_entry_t IS NOT NULL
                 AND time >= last_entry_t
                 AND (last_exit IS NULL OR last_entry_t > last_exit)
                THEN 1 ELSE 0 END AS signal,
           (ma_b + __UB_BOLL_K__ * sd_b) / NULLIF(close, 0) AS prio
    FROM kk
    ORDER BY time, ts_code
    ),
    -- ── 调度层 ①：合并成候选集（每腿每 bar 一行）──
    u AS (
    SELECT 'sh' AS leg, ts_code, time, signal,
           CAST(__SH_FRAC__ AS DOUBLE) * liq_mult AS w_leg,
           CAST(-1000.0 + coalesce(prio, 0) AS DOUBLE) AS prio,
           CAST(__SH_LEV__ AS DOUBLE) AS leverage
    -- 🔴 腿开关的**唯一**切点：关掉的腿在本分支输出 0 行 ⇒ 一行都不进 `u`（详见文件头「四腿独立开关」）
    FROM (SELECT ts_code, time + INTERVAL __SH_PHASE__ SECOND AS time, signal, prio, liq_mult
          FROM sh_s WHERE __LEG_SH_ON__) sh_s
    UNION ALL
    SELECT 'lb' AS leg, ts_code, time, signal,
           CAST(__LB_FRAC__ AS DOUBLE) AS w_leg,
           CAST(-100.0 + coalesce(prio, 0) AS DOUBLE) AS prio,
           CAST(__LB_LEV__ AS DOUBLE) AS leverage
    FROM (SELECT ts_code, time + INTERVAL __LB_PHASE__ SECOND AS time, signal, prio
          FROM lb_s WHERE __LEG_LB_ON__) lb_s
    UNION ALL
    SELECT 'panic' AS leg, ts_code, time, signal,
           CAST(__PN_FRAC__ AS DOUBLE) AS w_leg,
           CAST(0.0 + coalesce(prio, 0) AS DOUBLE) AS prio,
           CAST(__PN_LEV__ AS DOUBLE) AS leverage
    FROM (SELECT ts_code, time + INTERVAL __PN_PHASE__ SECOND AS time, signal, prio
          FROM panic_s WHERE __LEG_PN_ON__) panic_s
    UNION ALL
    SELECT 'ub' AS leg, ts_code, time, signal,
           CAST(__UB_FRAC__ AS DOUBLE) AS w_leg,
           CAST(100.0 + coalesce(prio, 0) AS DOUBLE) AS prio,
           CAST(__UB_LEV__ AS DOUBLE) AS leverage
    FROM (SELECT ts_code, time + INTERVAL __UB_PHASE__ SECOND AS time, signal, prio
          FROM ub_s WHERE __LEG_UB_ON__) ub_s
    ), live_sig AS (
      SELECT * FROM u WHERE signal <> 0
    ), best AS (
      -- 同一个 (标的, bar) 只留一个：prio 越小越优先（与引擎一致）
      SELECT *, row_number() OVER (PARTITION BY ts_code, time ORDER BY prio ASC, leg) AS rn FROM live_sig
    ), out_rows AS (
      -- 🔴 **开仓腿一律用 `frac` + `leverage`**（老板 2026-11-02 裁决 A：投多少保证金 × 加几倍）：
      --   引擎侧 `保证金 = 权益 × frac`、`名义 = 保证金 × 杠杆` ⇒ 名义/权益 = 原 w_leg×缩放。
      --   两种写法名义完全等价（`frac = w_leg_eff / leverage`），但**说人话**只需一个乘号。
      -- ⚠️ 原先这里还挂着「波动率目标 / 回撤刹车」两个乘子（`0.0 > 0 AND …`），恒 1.0 且其
      --   `LEFT JOIN mkt_dd` **一条都不中**（b4 桶起点 vs 调度层桶末，错位 3h45m，NOTES §13.6①）
      --   ⇒ 已知失效的开关比没有更危险，整段（含 mkt_ret / mkt_dd）已删。要复活必须先修 JOIN 口径。
      --   现存的全局标定量 = `sched_expo_cal`（缺省 1.0 = 关闭，`w_leg * 1.0` 逐位恒等）。
      SELECT b.ts_code, b.time, b.signal,
             b.w_leg * __SCHED_EXPO_CAL__ AS frac,
             CAST(NULL AS DOUBLE) AS weight,
             b.prio, b.leverage
      FROM best b WHERE b.rn = 1
      UNION ALL
      -- ── 调度层 ②：本 bar 没有任何腿想法 ⇒ **目标权重 ≈ 0**（`weight` = 目标语义：清了就平；
      --    `frac` 是"开仓/加仓多少保证金"，**没有平仓语义** ⇒ 平仓这一路必须留 weight）──
      SELECT u.ts_code, u.time, 0 AS signal, CAST(NULL AS DOUBLE) AS frac,
             0.000001 AS weight, 9.0 AS prio, u.leverage
      FROM (SELECT DISTINCT ts_code, time, leverage FROM u) u
      WHERE NOT EXISTS (SELECT 1 FROM live_sig s WHERE s.ts_code = u.ts_code AND s.time = u.time)
    )
    -- 两列都在、但**每行只填一列**（开仓 → frac；平仓 → weight）⇒ 满足"定仓只许一列"的策略层闸
    SELECT ts_code, time, CAST(signal AS INTEGER) AS signal, frac, weight, prio, leverage
    FROM out_rows ORDER BY time, ts_code
"""



R5_SYMS = ["1000BONKUSDT", "1000LUNCUSDT", "1000PEPEUSDT", "1000SHIBUSDT", "AAVEUSDT", "ADAUSDT", "APEUSDT", "APTUSDT", "ARBUSDT", "ARKUSDT", "ATOMUSDT", "AVAXUSDT", "AXSUSDT", "BCHUSDT", "BIGTIMEUSDT", "BLURUSDT", "BNBUSDT", "BTCUSDT", "CFXUSDT", "DOGEUSDT", "DOTUSDT", "DYDXUSDT", "EGLDUSDT", "ETCUSDT", "ETHUSDT", "FETUSDT", "FILUSDT", "GALAUSDT", "GASUSDT", "GMTUSDT", "ICPUSDT", "IMXUSDT", "INJUSDT", "IOTAUSDT", "LDOUSDT", "LINKUSDT", "LTCUSDT", "LUNA2USDT", "MASKUSDT", "MEMEUSDT", "MINAUSDT", "NEARUSDT", "OPUSDT", "ORDIUSDT", "PYTHUSDT", "RUNEUSDT", "SANDUSDT", "SEIUSDT", "SOLUSDT", "STXUSDT", "SUIUSDT", "SUSHIUSDT", "TIAUSDT", "TRBUSDT", "UNIUSDT", "WLDUSDT", "XRPUSDT", "YFIUSDT"]

def _v1_trim_target(xf, wt, cl, ops, ta, tfr):
    """v1 target series: freeze entry weight over a run; emulate manage() trim_at (reduce (1-tfr) once)."""
    n = len(xf)
    tw = np.zeros(n, dtype=float)
    i = 0
    while i < n:
        if xf[i] == 0.0:
            i += 1
            continue
        j = i
        while j + 1 < n and xf[j + 1] == xf[i]:
            j += 1
        sgn = np.sign(xf[i])
        ew = float(wt[i])
        if i + 1 <= j and np.isfinite(ops[i + 1]):
            ep = float(ops[i + 1])
        else:
            ep = float(cl[i])
        trimmed = False
        for k2 in range(i, j + 1):
            if k2 > i and (not trimmed) and ta > 0.0:
                rr = (cl[k2] / ep - 1.0) if sgn > 0 else (ep / cl[k2] - 1.0)
                if rr >= ta:
                    ew = ew * (1.0 - tfr)
                    trimmed = True
            tw[k2] = sgn * ew
        i = j + 1
    return tw


def manage(ctx):
    """W63: v1 的 trim 减档（只对 ISOI 持仓）。归属用**显式腿标识**：
    signal 的 leg 列在调度器里按来源声明（iso / r5）；manage 看 ctx.trades() 里该持仓
    开仓成交（action="open"、与 ctx.pos(s)["entry_time"] 同一成交时刻）的 leg 列
    （= 该仓位的归属声明）。不再用 leverage==2.0 推断。"""
    P_ = CONFIG["params"]
    _t_ = str(ctx.today)
    if len(_t_) <= 10:
        return None
    if float(P_.get("s2_manage_trim") or 0.0) <= 0.5:
        return None
    ta = float(P_.get("trim_at") or 0.0)
    if ta <= 0:
        return None
    F = float(P_.get("trim_frac") or (1.0 / 3.0))
    st = ctx.st if isinstance(ctx.st, dict) else None
    idx = st.get("_leg_entry") if st is not None else None
    if idx is None:
        idx = {}
        tr = ctx.trades()
        if tr is not None and len(tr) > 0 and "leg" in tr.columns and "symbol" in tr.columns and "time" in tr.columns:
            syms_ = tr["symbol"].astype(str).tolist()
            tms_ = tr["time"].astype(str).tolist()
            legs_ = tr["leg"].tolist()
            acts_ = tr["action"].astype(str).tolist() if "action" in tr.columns else [""] * len(syms_)
            for k_ in range(len(syms_)):
                lg = legs_[k_]
                if lg is None:
                    continue
                try:
                    if lg != lg:
                        continue
                except Exception:
                    pass
                if acts_[k_] == "open":
                    idx[(syms_[k_], tms_[k_])] = str(lg)
        if st is not None:
            st["_leg_entry"] = idx
    done = st.setdefault("trimmed", set()) if st is not None else set()
    for s in ctx.held:
        p = ctx.pos(s)
        if p is None:
            continue
        key = (str(s), str(p.get("entry_time")))
        if idx.get(key) != "iso":
            continue
        if key in done:
            continue
        ep = float(p["entry_price"]); mp = float(p["mark_price"])
        if ep <= 0 or mp <= 0:
            continue
        ret = (mp / ep - 1.0) if p["direction"] == "long" else (ep / mp - 1.0)
        if ret < ta:
            continue
        ctx.reduce(s, F, reason="trim %.4f" % F)
        done.add(key)
    return None


def signals(ctx):
    _P = CONFIG["params"]
    w0 = float(_P["weight"])
    wb = float(_P.get("weight_bear") or w0)
    lev = float(_P["leverage"])
    lb = int(_P.get("lookback") or 720)
    ne = int(_P.get("exclude_n") or 1)

    b = ctx.sql("SELECT ts_code, time, open, high, low, close, lsr_last, oi_last, qv20, taker_buy_ratio, top_lsr_last"
                " FROM bars ORDER BY ts_code, time")
    b["time"] = pd.to_datetime(b["time"])
    b = b[b["ts_code"].isin(set(SYMS))].reset_index(drop=True)
    OP = b.pivot(index="time", columns="ts_code", values="open")
    P = _panels(b)
    sel = _selections(P, lb, ne)
    allt = pd.DatetimeIndex(sorted(set(b["time"])))
    _bvt = b if float(_P.get("vt_core") or 0.0) <= 0.5 else b[b["ts_code"].isin(VT_CORE)]
    _pm = float(_P.get("pool_mode") or 0.0)
    if _pm > 2.5:
        _SC = _edge_scores(P, lb, float(_P.get("cand_every_m") or 3.0))
        ACT = _pool_rot_edge(b, allt, _SC, FLOAT_N, float(_P.get("edge_min") or 0.0))
        CANDM = None
    elif float(_P.get("cand_roll") or 0.0) > 0.5:
        CANDM = _cand_roll(b, allt, float(_P.get("cand_n") or 30.0),
                           float(_P.get("cand_win_bars") or 1080.0),
                           float(_P.get("cand_min_bars") or 500.0),
                           float(_P.get("cand_every_m") or 3.0))
    else:
        CANDM = None
    if _pm > 2.5:
        pass
    elif _pm > 0.5:
        ACT = _pool_rot_qv(b, allt, float(_P.get("qv_enter_rank") or 5.0),
                           float(_P.get("qv_exit_rank") or 10.0),
                           float(_P.get("qv_margin") or 2.0),
                           float(_P.get("qv_min") or 1e7), CANDM)
    else:
        ACT = _pool_rot(b, allt, float(_P["er_win"]), float(_P["er_enter"]), float(_P["er_exit"]),
                        float(_P["qv_min"]), float(_P.get("pool_fill") or 0.0))
    n_act = int(round(float(_P.get("n_active") or 10.0)))
    if float(_P.get("pool_check") or 0.0) > 0:
        _pool_selfcheck(ACT, n_act, float(_P.get("pool_check") or 0.0) > 0.5)
    ACTM = {}
    for s in P:
        if s in ACT.columns:
            ACTM[s] = ACT[s].reindex(P[s].index).fillna(False).to_numpy(bool)
        else:
            ACTM[s] = np.zeros(len(P[s]), dtype=bool)

    if float(_P.get("vt_on") or 0.0) > 0:
        K = _vol_scale(_bvt, float(_P.get("vt_win") or 60.0), float(_P.get("vt_lo") or 0.5),
                       float(_P.get("vt_hi") or 2.0))
    else:
        K = None

    p0 = str(CONFIG["period"][0])
    t0 = pd.to_datetime("%s-%s-%s" % (p0[0:4], p0[4:6], p0[6:8]))
    SP = {k: _P[k] for k in
          ("short_enter_lsr", "short_enter_oi", "short_require_oi_chg",
           "short_atr_max", "short_btc_ret24_max", "short_btc_ma_max",
           "short_mode", "new_enter_lsr", "new_exit_lsr", "new_atr_mult",
           "long_enter", "long_exit", "long_atr_mult",
           "new_require_oi", "new_oi_min", "new_require_oi_chg",
           "long_btc_gate", "long_trail", "long_trail_k",
           "long_tbr_max", "short_tbr_min", "long_btc_min", "short_btc_gate",
           "min_obs", "short_bounce_k", "short_ma_gate", "short_top_max",
           "short_dwell", "short_dwell_regime")}
    _isc = float(_P.get("iso_scale") or 1.0)
    _mon = float(_P.get("momo_on") or 0.0)
    _te_on = float(_P.get("s2_trim_emul") or 0.0) > 0.5
    _ta = float(_P.get("trim_at") or 0.0) if _te_on else 0.0
    _tf = float(_P.get("trim_frac") or (1.0 / 3.0)) if _te_on else 0.0
    _iso_used = set()
    _v1t = {}
    for s in SYMS:
        if s not in P:
            continue
        if float(_P.get("s2_pool5") or 0.0) > 0.5 and s not in FIXED5:
            continue
        d = P[s]
        base = _mask_for(d.index, s, sel)
        if float(_P.get("pool_exit") or 1.0) > 0.5:
            ok = base & ACTM[s]; blk = None
        else:
            ok = base; blk = base & ACTM[s]
        x = _machine(d, ok, SP, blk)
        st = _st_series(d)
        wf = float(_P.get("weight_float") or 0.0)
        w_base = np.where(st.values == 1, wb, w0) * _isc
        if wf > 0.0 and s not in FIXED5:
            w_base = np.full(len(d), wf, dtype=float) * _isc
        _soft = float(_P.get("long_btc_soft") or 0.0)
        if _soft > 0.0:
            _bmv = d["btc_ma"].to_numpy(float)
            _mult = np.clip(np.nan_to_num(_bmv, nan=0.0) / _soft, 0.0, 1.0)
            w_base = np.where(np.sign(x) >= 0, w_base * _mult, w_base)
        if K is not None:
            kk = K.reindex(pd.to_datetime(d.index).floor("D")).to_numpy(float)
            kk = np.where(np.isfinite(kk), kk, 1.0)
            wt = w_base * kk
        else:
            wt = w_base
        xf = x.astype(float)
        cl = d["close"].to_numpy(float)
        ops = OP[s].reindex(d.index).to_numpy(float) if s in OP.columns else np.full(len(d), np.nan)
        tw = _v1_trim_target(xf, wt, cl, ops, _ta, _tf)
        _v1t[s] = pd.Series(tw, index=d.index)
        if _mon <= 0.5 or np.abs(x).sum() > 0:
            _iso_used.add(s)

    if _mon > 0.5:
        _me = float(_P.get("momo_enter") or 0.50)
        _mh = int(float(_P.get("momo_hold") or 18))
        _mp = int(float(_P.get("momo_pos") or 5))
        _mw = float(_P.get("momo_weight") or 0.0225)
        _ml = int(float(_P.get("momo_lb") or 30))
        _cols = [ss for ss in P if ss not in _iso_used]
        C = pd.DataFrame({ss: P[ss]["close"] for ss in _cols}).sort_index()
        R30 = C / C.shift(_ml) - 1.0
        r30v = R30.to_numpy(float)
        Cidx = list(C.index)
        colpos = {ss: i for i, ss in enumerate(_cols)}
        state = pd.DataFrame(0, index=C.index, columns=_cols, dtype=np.int8)
        held = {}
        armed = {ss: True for ss in _cols}
        for ti in range(len(Cidx)):
            for s2 in list(held):
                held[s2] += 1
                if held[s2] >= _mh:
                    del held[s2]
                    armed[s2] = False
                else:
                    state.iat[ti, colpos[s2]] = 1
            for s2 in _cols:
                if s2 in held:
                    continue
                _v0 = r30v[ti, colpos[s2]]
                if _v0 == _v0 and _v0 <= _me:
                    armed[s2] = True
            if len(held) < _mp:
                cand = []
                for s2 in _cols:
                    if s2 in held or not armed[s2]:
                        continue
                    v = r30v[ti, colpos[s2]]
                    if v == v and v > _me:
                        cand.append((v, s2))
                cand.sort(reverse=True)
                for v, s2 in cand[: _mp - len(held)]:
                    held[s2] = 0
                    state.iat[ti, colpos[s2]] = 1
        for s2 in _cols:
            cl2 = P[s2]["close"].to_numpy(float)
            ops2 = OP[s2].reindex(P[s2].index).to_numpy(float) if s2 in OP.columns else np.full(len(cl2), np.nan)
            tw2 = _v1_trim_target(state[s2].reindex(P[s2].index).to_numpy(np.float64), np.full(len(cl2), _mw), cl2, ops2, _ta, _tf)
            _v1t[s2] = pd.Series(tw2, index=P[s2].index)

    # -------- W61 S2: shared 4-slot scheduler (ISOI two legs + Magic R5) --------
    # 规则（固定、不扫参）：
    #   1) 总并发槽位上限 = s2_slots (4)；槽位被占用直到该来源自己的目标归零（退出信号）。
    #   2) 只在"目标从 0 变非零"或反向的边沿接受新仓；满槽时该边沿作废（不排队、不重试）。
    #   3) 同币互斥：已有持仓的标的，另一来源不得再开（不叠仓）。
    #   4) 同一 bar 多候选时 tie-break：ISOI 优先 -> 目标权重绝对值降序 -> 代码字典序。
    #   5) 退出与入场在同一决策 bar 结算（退出腾出的槽位当根可被新边沿使用）。
    # v1 的 trim_at 未在本流里复刻（与 W60 融合件同一口径：无 manage / 目标权重流）。
    _fs = float(_P["fusion_v1_scale"]) if _P.get("fusion_v1_scale") is not None else 1.0
    _rs = float(_P["fusion_r5_scale"]) if _P.get("fusion_r5_scale") is not None else 1.0
    _slot_cap = int(round(float(_P.get("s2_slots") or 4)))
    syms_all = list(SYMS) + [ss for ss in R5_SYMS if ss not in set(SYMS)]
    rsql = _render(SQL_TEMPLATE, _P)
    _lit_ = ",".join("'" + str(x) + "'" for x in R5_SYMS)
    rsql = rsql.replace("FROM bars\n", "FROM bars\n      WHERE ts_code IN (" + _lit_ + ")\n", 1)
    rs = ctx.sql(rsql)
    rs["time"] = pd.to_datetime(rs["time"])
    fr = pd.to_numeric(rs["frac"], errors="coerce").fillna(0.0).astype(float)
    lv = pd.to_numeric(rs["leverage"], errors="coerce").fillna(0.0).astype(float)
    rs["w"] = rs["signal"].astype(float) * fr * lv * _rs
    tl = pd.DatetimeIndex(sorted(set(allt) | set(rs["time"])))
    n = len(tl); k = len(syms_all)
    V = np.zeros((n, k), dtype=float)
    R = np.zeros((n, k), dtype=float)
    RL = np.zeros((n, k), dtype=float)
    colmap = {s2: i2 for i2, s2 in enumerate(syms_all)}
    for s2, ser in _v1t.items():
        if s2 in colmap:
            V[:, colmap[s2]] = ser.reindex(tl).fillna(0.0).to_numpy(float) * _fs
    pw = rs.pivot_table(index="time", columns="ts_code", values="w", aggfunc="sum").reindex(tl).fillna(0.0)
    pl = rs.pivot_table(index="time", columns="ts_code", values="leverage", aggfunc="max").reindex(tl).fillna(0.0)
    for c in pw.columns:
        if c in colmap:
            R[:, colmap[c]] = pw[c].to_numpy(float)
            RL[:, colmap[c]] = pl[c].to_numpy(float)
    _gate_on = float(_P.get("s2_gate") or 0.0) > 0.5
    if _gate_on:
        _bc = P["BTCUSDT"]["close"].astype(float).sort_index()
        _br = _bc.pct_change()
        _gw = int(round(float(_P.get("s2_gate_win") or 60.0)))
        _bv = _br.rolling(_gw).std() * np.sqrt(365.0 * 6.0)
        _gt = (_br <= float(_P.get("s2_gate_ret") or -0.03)) | (_bv >= float(_P.get("s2_gate_vol") or 0.5))
        G = _gt.reindex(tl).fillna(False).to_numpy(bool)
    else:
        G = None
    _slotN = float(_P.get("h2_slot_usdt") or 45.0)
    C4 = _close4h_all(ctx, tl, syms_all)
    _gated_iso = 0
    _gated_r5 = 0
    T = np.zeros((n, k), dtype=float)
    LEV = np.full((n, k), float(lev), dtype=float)
    LEGV = np.empty((n, k), dtype="object")
    LEGV[:, :] = None
    held = {}
    for ti in range(n):
        pv = V[ti - 1] if ti > 0 else np.zeros(k)
        pr = R[ti - 1] if ti > 0 else np.zeros(k)
        # 1) exits / flips
        for c in list(held):
            own, sg, levv = held[c]
            tgt = V[ti, c] if own == 0 else R[ti, c]
            if tgt == 0.0 or (tgt > 0.0) != (sg > 0):
                del held[c]
        # 2) entry edges
        cands = []
        for c in range(k):
            if c in held:
                continue
            v = V[ti, c]
            if v != 0.0 and (pv[c] == 0.0 or (pv[c] > 0.0) != (v > 0.0)):
                if (not _gate_on) or (not G[ti]):
                    if _feasible(syms_all[c], C4[ti, c], _slotN):
                        cands.append((0, -abs(v), syms_all[c], c, v))
                    else:
                        _gated_iso += 1
            r = R[ti, c]
            if r != 0.0 and (pr[c] == 0.0 or (pr[c] > 0.0) != (r > 0.0)):
                if (not _gate_on) or G[ti]:
                    if _feasible(syms_all[c], C4[ti, c], _slotN):
                        cands.append((1, -abs(r), syms_all[c], c, r))
                    else:
                        _gated_r5 += 1
        cands.sort(key=lambda x: (x[0], x[1], x[2]))
        for own, negw, sym, c, w in cands:
            if len(held) >= _slot_cap:
                break
            held[c] = (own, 1 if w > 0 else -1, (float(lev) if own == 0 else (RL[ti, c] if RL[ti, c] > 0 else 3.0)))
        # 3) write targets
        for c, (own, sg, levv) in held.items():
            T[ti, c] = V[ti, c] if own == 0 else R[ti, c]
            LEV[ti, c] = levv
            LEGV[ti, c] = "iso" if own == 0 else "r5"
    print("[h2filter] slotN=%.2f gated_iso=%d gated_r5=%d" % (_slotN, _gated_iso, _gated_r5))
    prev = np.vstack([np.zeros((1, k)), T[:-1]])
    chg = ~np.isclose(T, prev, atol=1e-12)
    ti_idx, si_idx = np.where(chg)
    out = pd.DataFrame({"ts_code": [syms_all[j] for j in si_idx], "time": tl[ti_idx],
                        "w": T[ti_idx, si_idx], "lev": LEV[ti_idx, si_idx],
                        "leg": LEGV[ti_idx, si_idx]})
    ft = ctx.sql("SELECT ts_code, min(time) AS time FROM bars GROUP BY ts_code")
    ft["time"] = pd.to_datetime(ft["time"])
    init = pd.DataFrame({"ts_code": ft["ts_code"].values, "time": ft["time"].values,
                         "w": 0.0, "lev": float(lev), "leg": np.array([None] * len(ft), dtype="object")})
    out = pd.concat([out, init], ignore_index=True)
    out = out.drop_duplicates(subset=["ts_code", "time"], keep="last")
    out["signal"] = np.sign(out["w"]).astype(int)
    out["weight"] = np.where(out["signal"] == 0, 1e-6, out["w"].abs())
    out["leverage"] = out["lev"].astype(float)
    out["prio"] = 100.0
    g2 = out[["ts_code", "time", "signal", "weight", "leverage", "prio", "leg"]].sort_values(
        ["time", "ts_code"]).reset_index(drop=True)
    tbl = ctx.stage("s2_sig", g2)
    fp = tbl.replace("'", "''")
    return ctx.sql_signal(
        "SELECT ts_code, time, CAST(signal AS INTEGER) AS signal, CAST(weight AS DOUBLE) AS weight, "
        "CAST(leverage AS DOUBLE) AS leverage, CAST(prio AS DOUBLE) AS prio, CAST(leg AS VARCHAR) AS leg "
        "FROM '%s' WHERE ts_code IS NOT NULL AND time IS NOT NULL ORDER BY time, ts_code" % fp)
