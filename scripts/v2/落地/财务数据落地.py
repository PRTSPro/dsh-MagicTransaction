# -*- coding: utf-8 -*-
"""
T6 · 落地_财务数据
==================
🔴 现状（2026-11-10）：**本脚本已退役** —— tushare 通道凭据已死（40101/2002），且它**不在任何
   执行链**（实测 `rg` 无调用方，日更编排器不引用）。
   · 事实层现役口径 = `D:/A-data/fact/<表>/<YYYY>.parquet`（盘符/根目录的唯一来源是
     `scripts/v2/路径.py::FACT_ROOT`，本脚本第 84 行那句「业务层 = ducklake」也是旧口径）；
   · 业务层现役 = lake `ducklake_fin`（挂载见 `scripts/v2/lakedb.py`）；
   · 财务九表的**现役入口** = `scripts/v2/落地/财务免费源日更.py --重建视图`（通达信 gpcw，
     先落原始层 `gpcw` 域）。
   · 下面正文出现的 `parquet_v2` 一律是**旧名 / 历史路径**（2026-10-17 三层迁移前 E 盘的
     `E:/A-data/parquet_v2/`，该目录已删除）；读到它请换成 `FACT_ROOT/<表>/<YYYY>.parquet`。

全库财务数据拉取(tushare 财务板块九表)→ 事实层 `fact/<表>/<YYYY>.parquet`（旧名 `parquet_v2/<表>/<YYYY>.parquet`，2026-10-17 前）
(按报告期 end_date 年分文件,合并去重 + 原子写;全局限速 + 分钟级限频退避)

表清单(tushare「财务数据」板块全量):
    income(利润表 91字段) / balancesheet(资产负债表 157字段) / cashflow(现金流量表 97字段)
    fina_indicator(财务指标 168字段) / forecast(业绩预告) / express(业绩快报 32字段)
    fina_audit(审计意见) / fina_mainbz(主营业务构成) / disclosure_date(财报披露计划)

⚠️ income/balancesheet/fina_indicator/express 有大量"默认不显示"字段(实测默认返回
   85/137/99/15 列,文档全量 91/157/168/32)→ 必须显式传 fields 全字段列表
⚠️ 代理网关对财务接口强制"必填参数,标的"(不支持按 period/ann_date 全市场拉)
   → 按标的逐只拉
⚠️ 保留源端全部版本(report_type/update_flag);同键多版本按最新公告日保留
   (更正公告覆盖原披露),fina_mainbz 无公告日按内容键去重
⚠️ 财务数据有 2009 年以前的历史(最早 1991) → 年文件按 end_date 归属

── 增量模式设计(2026-09-19 v2:按报告期全市场) ────────────────────────────
① 日更 --增量(约 5~15 分钟,零启发式):
   六张 vip 全市场表(income/balancesheet/cashflow/fina_indicator/forecast/express)
   按「报告期」拉全市场(limit/offset 分页,实测 9000 行/页):只拉最近 2 个报告期,
   该期间的新披露与更正自动全覆盖,无需选股信号。
   disclosure_date 免标的按披露日(pre_date)逐日刷新;fina_audit 无 vip,走标的集
   (A 披露计划命中/B 去年同期命中/C 新股)+ 公告日窗口;fina_mainbz 无 vip 无公告日,
   日更跳过(月度②覆盖)。
   期数窗口之外的远期更正由②兜底(≤1 个月延迟)。
② 月度滚动全量 --force(约 9 小时,建议每月第一个周末):
   九表逐只全历史重拉,兜底一切(远期更正/audit/mainbz/任何 vip 缺口),自愈旧版本。
③ 失败补漏 --补漏:只重拉各表 failed 标的(全历史)。
实测依据(工作区 06/07/08 号探针):四大报表无标的查询被网关拒绝(必填参数,标的),
但 vip 接口放行;vip 数据与逐只拉取逐字段一致且版本更全(20260630 期 10,604 行 vs
逐只 9,744 行);vip 单次 2~70 秒——全历史回填用它并不比逐只快,故②维持逐只。

用法:
    python 财务数据落地.py --增量 --dry-run    # 预览报告期/请求量,不发请求
    python 财务数据落地.py --增量              # 日更(vip 按期全市场,幂等,约 5~15 分钟)
    python 财务数据落地.py --增量 --起 20260901 --止 20260919   # 手工指定 dd/audit 公告日窗口
    python 财务数据落地.py --force            # 月度滚动全量
    python 财务数据落地.py --limit 20         # 试跑(前 20 只)
    python 财务数据落地.py --表 income,cashflow --增量        # 只增量指定表
    python 财务数据落地.py --补漏             # 只拉各表 failed 的标的
    python 财务数据落地.py --注册视图         # 只把 parquet 注册为 DuckDB 视图
"""
_KNOWN_FLAGS = ('--dry-run', '--force', '--limit', '--增量', '--止', '--注册视图', '--补漏', '--表', '--起')   # CLI 参数白名单（2026-09-30 审计 P0-2）

import os, sys, time, random, threading, json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import pandas as pd

for k in ["HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"]:
    os.environ.pop(k, None)

sys.path.insert(0, r"E:\A-data\scripts\v2")
from lakedb import lake_attach, notify_backup            # noqa: E402

URL = "https://t.xiaodefa.top/"
ROOT = Path(r"E:\A-data")
sys.path.insert(0, str(ROOT / "scripts" / "v2"))
from 路径 import RAW_ROOT, FACT_ROOT  # noqa: E402  (2026-10-17 三层架构迁移)
STATE_DIR = ROOT / "_state" / "财务"


def _token():
    """tushare token(2026-09-26 审查 P0-3 出库):本地不入库文件 *.local 优先,其次环境变量"""
    p = ROOT / "tushare_token.local"
    if p.exists():
        return p.read_text(encoding="utf-8").strip()
    t = os.environ.get("TUSHARE_TOKEN", "").strip()
    if t:
        return t
    raise SystemExit("缺少 tushare token:写 E:/A-data/tushare_token.local 或设 TUSHARE_TOKEN")


TOKEN = _token()


def all_codes():
    """标的全集(含退市):业务层 lake 的 stock_universe。
    2026-09-26 审查 P0-5:原来源 parquet/1min 已随 v1 退役删除,glob 得空集 → 静默零拉取。
    2026-09-28 起:业务层 = ducklake(minute_v2.duckdb 已退役)。"""
    import duckdb
    con = duckdb.connect()
    lake_attach(con, "biz", alias="bizck", ro=True)
    try:
        rows = con.execute("SELECT ts_code FROM bizck.stock_universe").fetchall()
    finally:
        con.close()
    return sorted(r[0] for r in rows)
JOBS = 8
RETRY = 4
RATE0 = 240.0        # 起始全局限速(请求/分钟);撞限频自适应下调
MAX_INTERVAL = 3.0   # 单请求间隔上限(秒)
FLUSH_EVERY = 50     # 进度每 N 只落盘一次
FULL_PULL_DATE = "20260919"   # 首次全量完成日;增量状态丢失时以此续窗(重拉幂等,安全)

# 官方文档全字段(含"默认不显示");None = 不传 fields(默认返回已全)
FIELDS = {
    "income": "ts_code,ann_date,f_ann_date,end_date,report_type,comp_type,end_type,"
              "basic_eps,diluted_eps,total_revenue,revenue,int_income,prem_earned,"
              "comm_income,n_commis_income,n_oth_income,n_oth_b_income,prem_income,"
              "out_prem,une_prem_reser,reins_income,n_sec_tb_income,n_sec_uw_income,"
              "n_asset_mg_income,oth_b_income,fv_value_chg_gain,invest_income,"
              "ass_invest_income,forex_gain,total_cogs,oper_cost,int_exp,comm_exp,"
              "biz_tax_surchg,sell_exp,admin_exp,fin_exp,assets_impair_loss,prem_refund,"
              "compens_payout,reser_insur_liab,div_payt,reins_exp,oper_exp,"
              "compens_payout_refu,insur_reser_refu,reins_cost_refund,other_bus_cost,"
              "operate_profit,non_oper_income,non_oper_exp,nca_disploss,total_profit,"
              "income_tax,n_income,n_income_attr_p,minority_gain,oth_compr_income,"
              "t_compr_income,compr_inc_attr_p,compr_inc_attr_m_s,ebit,ebitda,"
              "insurance_exp,undist_profit,distable_profit,rd_exp,fin_exp_int_exp,"
              "fin_exp_int_inc,transfer_surplus_rese,transfer_housing_imprest,"
              "transfer_oth,adj_lossgain,withdra_legal_surplus,withdra_legal_pubfund,"
              "withdra_biz_devfund,withdra_rese_fund,withdra_oth_ersu,workers_welfare,"
              "distr_profit_shrhder,prfshare_payable_dvd,comshare_payable_dvd,"
              "capit_comstock_div,net_after_nr_lp_correct,credit_impa_loss,"
              "net_expo_hedging_benefits,oth_impair_loss_assets,total_opcost,"
              "amodcost_fin_assets,oth_income,asset_disp_income,continued_net_profit,"
              "end_net_profit,update_flag",
    "balancesheet":
              "ts_code,ann_date,f_ann_date,end_date,report_type,comp_type,end_type,"
              "total_share,cap_rese,undistr_porfit,surplus_rese,special_rese,money_cap,"
              "trad_asset,notes_receiv,accounts_receiv,oth_receiv,prepayment,div_receiv,"
              "int_receiv,inventories,amor_exp,nca_within_1y,sett_rsrv,"
              "loanto_oth_bank_fi,premium_receiv,reinsur_receiv,reinsur_res_receiv,"
              "pur_resale_fa,oth_cur_assets,total_cur_assets,fa_avail_for_sale,"
              "htm_invest,lt_eqt_invest,invest_real_estate,time_deposits,oth_assets,"
              "lt_rec,fix_assets,cip,const_materials,fixed_assets_disp,"
              "produc_bio_assets,oil_and_gas_assets,intan_assets,r_and_d,goodwill,"
              "lt_amor_exp,defer_tax_assets,decr_in_disbur,oth_nca,total_nca,"
              "cash_reser_cb,depos_in_oth_bfi,prec_metals,deriv_assets,"
              "rr_reins_une_prem,rr_reins_outstd_cla,rr_reins_lins_liab,"
              "rr_reins_lthins_liab,refund_depos,ph_pledge_loans,refund_cap_depos,"
              "indep_acct_assets,client_depos,client_prov,transac_seat_fee,"
              "invest_as_receiv,total_assets,lt_borr,st_borr,cb_borr,"
              "depos_ib_deposits,loan_oth_bank,trading_fl,notes_payable,acct_payable,"
              "adv_receipts,sold_for_repur_fa,comm_payable,payroll_payable,"
              "taxes_payable,int_payable,div_payable,oth_payable,acc_exp,deferred_inc,"
              "st_bonds_payable,payable_to_reinsurer,rsrv_insur_cont,acting_trading_sec,"
              "acting_uw_sec,non_cur_liab_due_1y,oth_cur_liab,total_cur_liab,"
              "bond_payable,lt_payable,specific_payables,estimated_liab,defer_tax_liab,"
              "defer_inc_non_cur_liab,oth_ncl,total_ncl,depos_oth_bfi,deriv_liab,depos,"
              "agency_bus_liab,oth_liab,prem_receiv_adva,depos_received,ph_invest,"
              "reser_une_prem,reser_outstd_claims,reser_lins_liab,reser_lthins_liab,"
              "indept_acc_liab,pledge_borr,indem_payable,policy_div_payable,total_liab,"
              "treasury_share,ordin_risk_reser,forex_differ,invest_loss_unconf,"
              "minority_int,total_hldr_eqy_exc_min_int,total_hldr_eqy_inc_min_int,"
              "total_liab_hldr_eqy,lt_payroll_payable,oth_comp_income,oth_eqt_tools,"
              "oth_eqt_tools_p_shr,lending_funds,acc_receivable,st_fin_payable,payables,"
              "hfs_assets,hfs_sales,cost_fin_assets,fair_value_fin_assets,cip_total,"
              "oth_pay_total,long_pay_total,debt_invest,oth_debt_invest,oth_eq_invest,"
              "oth_illiq_fin_assets,oth_eq_ppbond,receiv_financing,use_right_assets,"
              "lease_liab,contract_assets,contract_liab,accounts_receiv_bill,"
              "accounts_pay,oth_rcv_total,fix_assets_total,update_flag",
    "cashflow":
              "ts_code,ann_date,f_ann_date,end_date,comp_type,report_type,end_type,"
              "net_profit,finan_exp,c_fr_sale_sg,recp_tax_rends,n_depos_incr_fi,"
              "n_incr_loans_cb,n_inc_borr_oth_fi,prem_fr_orig_contr,n_incr_insured_dep,"
              "n_reinsur_prem,n_incr_disp_tfa,ifc_cash_incr,n_incr_disp_faas,"
              "n_incr_loans_oth_bank,n_cap_incr_repur,c_fr_oth_operate_a,"
              "c_inf_fr_operate_a,c_paid_goods_s,c_paid_to_for_empl,c_paid_for_taxes,"
              "n_incr_clt_loan_adv,n_incr_dep_cbob,c_pay_claims_orig_inco,"
              "pay_handling_chrg,pay_comm_insur_plcy,oth_cash_pay_oper_act,"
              "st_cash_out_act,n_cashflow_act,oth_recp_ral_inv_act,"
              "c_disp_withdrwl_invest,c_recp_return_invest,n_recp_disp_fiolta,"
              "n_recp_disp_sobu,stot_inflows_inv_act,c_pay_acq_const_fiolta,"
              "c_paid_invest,n_disp_subs_oth_biz,oth_pay_ral_inv_act,"
              "n_incr_pledge_loan,stot_out_inv_act,n_cashflow_inv_act,c_recp_borrow,"
              "proc_issue_bonds,oth_cash_recp_ral_fnc_act,stot_cash_in_fnc_act,"
              "free_cashflow,c_prepay_amt_borr,c_pay_dist_dpcp_int_exp,"
              "incl_dvd_profit_paid_sc_ms,oth_cashpay_ral_fnc_act,stot_cashout_fnc_act,"
              "n_cash_flows_fnc_act,eff_fx_flu_cash,n_incr_cash_cash_equ,"
              "c_cash_equ_beg_period,c_cash_equ_end_period,c_recp_cap_contrib,"
              "incl_cash_rec_saims,uncon_invest_loss,prov_depr_assets,depr_fa_coga_dpba,"
              "amort_intang_assets,lt_amort_deferred_exp,decr_deferred_exp,incr_acc_exp,"
              "loss_disp_fiolta,loss_scr_fa,loss_fv_chg,invest_loss,"
              "decr_def_inc_tax_assets,incr_def_inc_tax_liab,decr_inventories,"
              "decr_oper_payable,incr_oper_payable,others,im_net_cashflow_oper_act,"
              "conv_debt_into_cap,conv_copbonds_due_within_1y,fa_fnc_leases,"
              "im_n_incr_cash_equ,net_dism_capital_add,net_cash_rece_sec,"
              "credit_impa_loss,use_right_asset_dep,oth_loss_asset,end_bal_cash,"
              "beg_bal_cash,end_bal_cash_equ,beg_bal_cash_equ,update_flag",
    "fina_indicator":
              "ts_code,ann_date,end_date,eps,dt_eps,total_revenue_ps,revenue_ps,"
              "capital_rese_ps,surplus_rese_ps,undist_profit_ps,extra_item,profit_dedt,"
              "gross_margin,current_ratio,quick_ratio,cash_ratio,invturn_days,"
              "arturn_days,inv_turn,ar_turn,ca_turn,fa_turn,assets_turn,op_income,"
              "valuechange_income,interst_income,daa,ebit,ebitda,fcff,fcfe,"
              "current_exint,noncurrent_exint,interestdebt,netdebt,tangible_asset,"
              "working_capital,networking_capital,invest_capital,retained_earnings,"
              "diluted2_eps,bps,ocfps,retainedps,cfps,ebit_ps,fcff_ps,fcfe_ps,"
              "netprofit_margin,grossprofit_margin,cogs_of_sales,expense_of_sales,"
              "profit_to_gr,saleexp_to_gr,adminexp_of_gr,finaexp_of_gr,impai_ttm,"
              "gc_of_gr,op_of_gr,ebit_of_gr,roe,roe_waa,roe_dt,roa,npta,roic,"
              "roe_yearly,roa2_yearly,roe_avg,opincome_of_ebt,investincome_of_ebt,"
              "n_op_profit_of_ebt,tax_to_ebt,dtprofit_to_profit,salescash_to_or,"
              "ocf_to_or,ocf_to_opincome,capitalized_to_da,debt_to_assets,assets_to_eqt,"
              "dp_assets_to_eqt,ca_to_assets,nca_to_assets,tbassets_to_totalassets,"
              "int_to_talcap,eqt_to_talcapital,currentdebt_to_debt,longdeb_to_debt,"
              "ocf_to_shortdebt,debt_to_eqt,eqt_to_debt,eqt_to_interestdebt,"
              "tangibleasset_to_debt,tangasset_to_intdebt,tangibleasset_to_netdebt,"
              "ocf_to_debt,ocf_to_interestdebt,ocf_to_netdebt,ebit_to_interest,"
              "longdebt_to_workingcapital,ebitda_to_debt,turn_days,roa_yearly,roa_dp,"
              "fixed_assets,profit_prefin_exp,non_op_profit,op_to_ebt,nop_to_ebt,"
              "ocf_to_profit,cash_to_liqdebt,cash_to_liqdebt_withinterest,op_to_liqdebt,"
              "op_to_debt,roic_yearly,total_fa_trun,profit_to_op,q_opincome,"
              "q_investincome,q_dtprofit,q_eps,q_netprofit_margin,q_gsprofit_margin,"
              "q_exp_to_sales,q_profit_to_gr,q_saleexp_to_gr,q_adminexp_to_gr,"
              "q_finaexp_to_gr,q_impair_to_gr_ttm,q_gc_to_gr,q_op_to_gr,q_roe,q_dt_roe,"
              "q_npta,q_opincome_to_ebt,q_investincome_to_ebt,q_dtprofit_to_profit,"
              "q_salescash_to_or,q_ocf_to_sales,q_ocf_to_or,basic_eps_yoy,dt_eps_yoy,"
              "cfps_yoy,op_yoy,ebt_yoy,netprofit_yoy,dt_netprofit_yoy,ocf_yoy,roe_yoy,"
              "bps_yoy,assets_yoy,eqt_yoy,tr_yoy,or_yoy,q_gr_yoy,q_gr_qoq,q_sales_yoy,"
              "q_sales_qoq,q_op_yoy,q_op_qoq,q_profit_yoy,q_profit_qoq,"
              "q_netprofit_yoy,q_netprofit_qoq,equity_yoy,rd_exp,update_flag",
    "express":
              "ts_code,ann_date,end_date,revenue,operate_profit,total_profit,n_income,"
              "total_assets,total_hldr_eqy_exc_min_int,diluted_eps,diluted_roe,"
              "yoy_net_profit,bps,yoy_sales,yoy_op,yoy_tp,yoy_dedu_np,yoy_eps,yoy_roe,"
              "growth_assets,yoy_equity,growth_bps,or_last_year,op_last_year,"
              "tp_last_year,np_last_year,eps_last_year,open_net_assets,open_bps,"
              "perf_summary,is_audit,remark,update_flag",
    "forecast": None,          # 12+update_flag 默认即全
    "fina_audit": None,        # 7 列默认即全
    "fina_mainbz": None,       # 8 列默认即全(type 不传=行业+产品都拉)
    "disclosure_date": None,   # 5 列默认即全
}

# 🔴 表清单的**唯一正本** = `scripts\v2\财务规则.py::TABLES`（DEF-20261110-40）。
# 本文件的 FIELDS 只负责**逐表字段串**；表名集合必须与 TABLES 完全一致。
# 这里做 fail-closed 断言（而不是信任两处人工同步）：谁少一张、谁多一张，
# **import 那一刻就炸** —— 否则「加表只改一处」会让视图不建、判据不查，且没有任何判据会红。
# sys.path 已在上面（模块头）插入 scripts\v2，这里直接 import 纯常量模块（无 IO、无 tushare）。
from 财务规则 import TABLES as _TABLES                            # noqa: E402
if set(FIELDS) != set(_TABLES):
    raise SystemExit(
        "财务表清单不一致（fail-closed）：\n"
        f"  财务数据落地.py::FIELDS = {sorted(FIELDS)}\n"
        f"  财务规则.py::TABLES      = {sorted(_TABLES)}\n"
        f"  只在 FIELDS：{sorted(set(FIELDS) - set(_TABLES))}\n"
        f"  只在 TABLES：{sorted(set(_TABLES) - set(FIELDS))}\n"
        "→ 改表清单请改 财务规则.py，并在此补/删对应字段串")
# 各表去重键(候选,按实际存在的列取用;缺列自动降级)
# ⚠️ 键必须含 update_flag 且含 ann_date:fina_indicator 的更正版常与原版同日发布
#    (ann_date 相同),缺 uf 会折叠同日双版本;vip 响应缺 uf 由 dedupe_versions
#    第二层"富行覆盖"处理(2026-09-19 踩过 -4,908 行与 -151,655 行两次坑)
KEYS = {
    "fina_indicator": ["ts_code", "end_date", "update_flag", "ann_date"],
    "fina_mainbz": ["ts_code", "end_date", "bz_item", "bz_code"],
    "fina_audit": ["ts_code", "end_date", "ann_date"],
    "disclosure_date": ["ts_code", "end_date", "ann_date"],
}
DEFAULT_KEYS = ["ts_code", "end_date", "report_type", "update_flag", "ann_date"]

_tls = threading.local()
_pace = threading.Lock()
_interval = [60.0 / RATE0]
_next_t = [0.0]


def throttle():
    """全局令牌节流:任意两次请求间隔不小于 _interval"""
    with _pace:
        now = time.monotonic()
        t = max(now, _next_t[0])
        _next_t[0] = t + _interval[0]
    if t > now:
        time.sleep(t - now)


def slow_down():
    with _pace:
        _interval[0] = min(_interval[0] * 1.5, MAX_INTERVAL)


def speed_up():
    with _pace:
        _interval[0] = max(_interval[0] * 0.95, 60.0 / RATE0)


def atomic_parquet(g, f):
    """原子落盘:写 .tmp 再 os.replace,中途断电不损坏原文件"""
    tmp = f.with_name(f.name + ".tmp")
    g.to_parquet(tmp, index=False)
    os.replace(tmp, f)


# ── 统一日志（2026-10-12 接入）：人读输出照旧走下面那个 print，同一条同时落盘 logs\
# 契约正本 .agents\docs\日志系统.md（一次进程运行 = 一个 logs\<日期>\<run_id>.jsonl）
import os as _os_log, sys as _sys_log
_sys_log.path.insert(0, _os_log.path.dirname(_os_log.path.dirname(_os_log.path.abspath(__file__))))
from 日志 import setup as _日志setup
_LOG = _日志setup("财务数据落地")


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)
    _LOG.info(msg, quiet=True)   # 只落盘：人读那行仍由上面的 print 出


def get_pro():
    if not hasattr(_tls, "pro"):
        import tushare as ts
        p = ts.pro_api(TOKEN)
        p._DataApi__http_url = URL
        _tls.pro = p
    return _tls.pro


class Progress:
    """每表独立进度:done / failed,断点续跑;主线程内操作,无锁需求"""

    def __init__(self, api):
        self.api = api
        self.path = STATE_DIR / f"{api}_progress.json"
        self.data = {"done": [], "failed": {}}
        if self.path.exists():
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
        self._since_flush = 0

    def pending(self, codes, patch=False, force=False):
        if force:
            return list(codes)
        done = set(self.data["done"])
        if patch:
            return [c for c in codes if c in self.data["failed"]]
        return [c for c in codes if c not in done]

    def mark_done(self, code):
        self.data["done"].append(code)
        self.data["failed"].pop(code, None)
        self._maybe_flush()

    def mark_fail(self, code, err):
        self.data["failed"][code] = err[:200]
        self._maybe_flush()

    def _maybe_flush(self):
        self._since_flush += 1
        if self._since_flush >= FLUSH_EVERY:
            self.flush()

    def flush(self):
        self._since_flush = 0
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False),
                       encoding="utf-8")
        os.replace(tmp, self.path)


def fetch_one(api, code, window=None, retry=RETRY):
    """window=(起,止) 为公告日过滤;网关不支持时自动降级全历史(合并去重保证正确)"""
    fields = FIELDS[api]
    use_window = window is not None
    for i in range(retry):
        throttle()
        try:
            kw = {"ts_code": code}
            if fields:
                kw["fields"] = fields
            if use_window:
                kw["start_date"], kw["end_date"] = window
            df = getattr(get_pro(), api)(**kw)
            speed_up()
            return df if df is not None else pd.DataFrame()
        except Exception as e:
            msg = str(e)
            if use_window and "过快" not in msg and "频率" not in msg:
                use_window = False        # 窗口参数不被该表支持 → 降级为全历史
                continue
            if i == retry - 1:
                return msg
            if "过快" in msg or "频率" in msg:
                # 限频窗口是分钟级:退避 30~45s 躲到窗口重置,并全局降速
                slow_down()
                time.sleep(30 + random.uniform(0, 15))
            else:
                time.sleep(2 ** (i + 1))
    return "重试耗尽"


def normalize_schema(df):
    """schema 统一:纯数值的 object 列转 float64(tushare 全空列是 object→pyarrow
    null 类型,与有值年的 float64 冲突);文本列(summary 等)保持原样"""
    for c in df.columns:
        if str(df[c].dtype) != "object":
            continue
        s = df[c].dropna()
        if s.empty or all(isinstance(v, (int, float)) and not isinstance(v, bool)
                          for v in s.head(200)):
            df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


def dedupe_versions(df, keys):
    """双层身份去重(保留全部公告版本):
    ① 完整身份 = 内容键+update_flag(有则参与)+ann_date,按最新公告日保留
       ——同日发布的原版/更正版靠 uf 区分,不折叠
    ② 富行覆盖:无 uf 的行(vip 来源)若与含 uf 行的(ts,end,ann) 重合则让位,
       避免同一公告在逐只源与 vip 源之间重复;同日双版本均含 uf,不受影响
    无公告日的表(fina_mainbz)按内容键去重"""
    if "ann_date" not in df.columns:
        return df.drop_duplicates(subset=keys)
    ord_col = "f_ann_date" if "f_ann_date" in df.columns else "ann_date"
    df = df.copy()
    df["_ord"] = df[ord_col].fillna(df["ann_date"]).fillna("")
    df["_has_uf"] = df["update_flag"].notna() \
        if "update_flag" in df.columns else False
    df = (df.sort_values(["_ord", "_has_uf"], kind="stable")
            .drop_duplicates(subset=keys, keep="last"))
    if "update_flag" in df.columns:
        base = [k for k in keys if k != "update_flag"]
        if base and df["update_flag"].notna().any():
            rich = set(map(tuple, df.loc[df["update_flag"].notna(), base]
                           .astype(str).values.tolist()))
            poor = df["update_flag"].isna()
            poor_id = df.loc[poor, base].astype(str).apply(tuple, axis=1)
            df = df[~(poor & poor_id.isin(rich))]
    # ③ 空 ann_date 的行:若存在同身份(除 ann 外)且 ann 非空的行,则删空行
    if "ann_date" in df.columns:
        base_a = [k for k in keys if k != "ann_date"]
        empty = df["ann_date"].fillna("") == ""
        if base_a and empty.any() and (~empty).any():
            filled = set(map(tuple, df.loc[~empty, base_a].astype(str).values.tolist()))
            empty_id = df.loc[empty, base_a].astype(str).apply(tuple, axis=1)
            df = df[~(empty & empty_id.isin(filled))]
    return df.drop(columns=["_ord", "_has_uf"])


def count_parquet_rows(out_dir):
    import pyarrow.parquet as pq
    if not out_dir.exists():
        return 0
    return sum(pq.ParquetFile(f).metadata.num_rows
               for f in out_dir.glob("????.parquet"))


def merge_and_save(api, frames):
    """合并去重后按 end_date 年写文件(与已有文件合并,幂等);返回落盘总行数"""
    out_dir = FACT_ROOT / api
    out_dir.mkdir(parents=True, exist_ok=True)
    if not frames:
        return count_parquet_rows(out_dir)
    all_df = normalize_schema(pd.concat(frames, ignore_index=True))
    cand = KEYS.get(api, DEFAULT_KEYS)
    all_keys = [k for k in cand if k in all_df.columns]
    all_df = dedupe_versions(all_df, all_keys)
    all_df["year"] = all_df["end_date"].astype(str).str[:4]
    for y, g in all_df.groupby("year"):
        f = out_dir / f"{y}.parquet"
        g = g.drop(columns=["year"])
        if f.exists():
            old = pd.read_parquet(f)
            # 键取新旧列并集:新帧缺版本列(如 fina_indicator vip 无 update_flag)
            # 时不得按粗键把旧文件的多版本折叠掉
            uk = [k for k in cand if k in g.columns or k in old.columns]
            g = dedupe_versions(pd.concat([old, g], ignore_index=True), uk)
        else:
            g = dedupe_versions(g, all_keys)
        atomic_parquet(g.sort_values(["ts_code", "end_date"]), f)
    return count_parquet_rows(out_dir)


def run_table(api, codes, patch=False, force=False, window=None):
    """拉一张表;window 非空 = 增量模式(不写进度,失败由窗口续拉兜底)"""
    incr = window is not None
    if incr:
        todo = list(codes)
        rows_before = count_parquet_rows(FACT_ROOT / api)
        log(f"[{api}] 增量 {len(todo)} 只,公告日窗口 {window[0]}~{window[1]}")
    else:
        prog = Progress(api)
        todo = prog.pending(codes, patch, force)
        log(f"[{api}] 标的 {len(codes)} 只,待拉 {len(todo)} 只"
            f"(已完成 {len(prog.data['done'])},失败 {len(prog.data['failed'])})")
    if not todo:
        log(f"[{api}] 无待拉标的,跳过")
        return {"fails": 0, "new_rows": 0}

    frames, fails, empty = [], [], []
    t0 = time.time()
    with ThreadPoolExecutor(JOBS) as ex:
        futs = {ex.submit(fetch_one, api, c, window): c for c in todo}
        for n, fut in enumerate(as_completed(futs), 1):
            code = futs[fut]
            r = fut.result()
            if isinstance(r, str):            # 异常消息 = 失败
                fails.append(code)
                if not incr:
                    Progress(api).mark_fail(code, r)
            elif r.empty:
                if not incr:
                    empty.append(code)        # 源端无数据也记 done
                    Progress(api).mark_done(code)
            else:
                frames.append(r)
                if not incr:
                    Progress(api).mark_done(code)
            if n % 200 == 0:
                rate = n / (time.time() - t0) * 60
                log(f"  [{api}] {n}/{len(todo)}  实测 {rate:.0f} 请求/分  "
                    f"已用 {time.time()-t0:.0f}s")
            if len(frames) >= 1500:           # 分批落盘,防内存与断电全损
                log(f"  [{api}] 中途落盘 {len(frames)} 只…")
                merge_and_save(api, frames)
                frames = []
    if not incr:
        Progress(api).flush()

    rows_after = merge_and_save(api, frames)
    new_rows = rows_after - (rows_before if incr else 0)
    log(f"[{api}] 完成:库内 {rows_after:,} 行"
        + (f"(新增 {new_rows:,})" if incr else "")
        + f" / 空 {len(empty)} 只 / 失败 {len(fails)} 只 / 耗时 {time.time()-t0:.0f}s")
    if fails:
        log(f"  失败清单(前 10): {fails[:10]}")
    if empty and not incr:
        (STATE_DIR / f"{api}_空标的.json").write_text(
            json.dumps(sorted(empty), ensure_ascii=False), encoding="utf-8")
    return {"fails": len(fails), "new_rows": new_rows}


def compute_active(codes, ws, we):
    """增量活跃标的集(全部由本地数据推导,0 请求):
    A 披露计划命中 / B 去年同期实际披露命中 / C 全量后无财务数据的新标的"""
    dd_files = sorted((FACT_ROOT / "disclosure_date").glob("????.parquet"))
    A, B = set(), set()
    if dd_files:
        dd = pd.concat(
            [pd.read_parquet(f, columns=["ts_code", "pre_date", "actual_date"])
             for f in dd_files], ignore_index=True)
        s = dd["pre_date"].fillna("").astype(str)
        A = set(dd.loc[(s >= ws) & (s <= we), "ts_code"])
        act = dd["actual_date"].fillna("").astype(str)
        ok = act.str.fullmatch(r"\d{8}")
        av, dv = act[ok], dd.loc[ok, "ts_code"]
        ly = (av.str[:4].astype(int) + 1).astype(str) + av.str[4:]
        B = set(dv.loc[(ly >= ws) & (ly <= we)])
    have = set()
    inc_dir = FACT_ROOT / "income"
    for f in inc_dir.glob("????.parquet"):
        have.update(pd.read_parquet(f, columns=["ts_code"])["ts_code"].unique())
    ppath = STATE_DIR / "income_progress.json"
    done = set(json.loads(ppath.read_text(encoding="utf-8"))["done"]) \
        if ppath.exists() else set()
    C = set(codes) - have - done
    active = sorted(((A | B | C) & set(codes)))
    return {"A计划": A, "B去年同期": B, "C新标的": C, "active": active}


VIP_MAP = {  # 免标的、按报告期拉全市场的 vip 接口(网关实测放行,2026-09-19)
    "income": "income_vip", "balancesheet": "balancesheet_vip",
    "cashflow": "cashflow_vip", "fina_indicator": "fina_indicator_vip",
    "forecast": "forecast_vip", "express": "express_vip",
}
VIP_PAGE = 9000   # 单页行数(实测 income/balancesheet/cashflow 首页在此截断,翻页可取全)


def recent_periods(d, n=2):
    """d 之前(含)的最近 n 个报告期(季末,yyyymmdd)"""
    ends = [f"{yy}{mm}" for yy in (int(d[:4]), int(d[:4]) - 1)
            for mm in ("1231", "0930", "0630", "0331")]
    return sorted({p for p in ends if p <= d}, reverse=True)[:n]


def days_between(ws, we, cap=12):
    from datetime import datetime, timedelta
    d0 = datetime.strptime(ws, "%Y%m%d")
    d1 = datetime.strptime(we, "%Y%m%d")
    return [(d0 + timedelta(i)).strftime("%Y%m%d")
            for i in range((d1 - d0).days + 1)][:cap]


def fetch_vip(api, period, retry=3):
    """vip 按报告期拉全市场,自动翻页;异常重试后抛出"""
    name = VIP_MAP[api]
    err = ""
    for i in range(retry):
        try:
            frames, offset = [], 0
            while True:
                throttle()
                df = getattr(get_pro(), name)(period=period,
                                              limit=VIP_PAGE, offset=offset)
                if df is None or df.empty:
                    break
                frames.append(df)
                speed_up()
                if len(df) < VIP_PAGE or offset > 300000:
                    break
                offset += len(df)
            return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
        except Exception as e:
            err = str(e)
            if i == retry - 1:
                raise
            if "过快" in err or "频率" in err:
                slow_down()
                time.sleep(30 + random.uniform(0, 15))
            else:
                time.sleep(2 ** (i + 1))
    raise RuntimeError(err)


def fetch_dd_days(days, retry=3):
    """disclosure_date 免标的按披露日拉全市场(预约计划刷新);返回 DataFrame 列表"""
    frames = []
    for d in days:
        err = ""
        for i in range(retry):
            try:
                throttle()
                df = get_pro().disclosure_date(pre_date=d)
                speed_up()
                if df is not None and not df.empty:
                    frames.append(df)
                break
            except Exception as e:
                err = str(e)
                if i == retry - 1:
                    raise
                if "过快" in err or "频率" in err:
                    slow_down()
                    time.sleep(30 + random.uniform(0, 15))
                else:
                    time.sleep(2 ** (i + 1))
    return frames


def load_incr_state():
    p = STATE_DIR / "增量_状态.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return {"last_success": FULL_PULL_DATE, "history": []}


def save_incr_state(st):
    st["history"] = st.get("history", [])[-60:]
    p = STATE_DIR / "增量_状态.json"
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def run_incremental(codes, apis, dry_run=False, ws=None, we=None):
    """日更增量:vip 按报告期拉全市场(当期+上期) + dd 披露日窗口 + audit 标的集"""
    st = load_incr_state()
    we = we or time.strftime("%Y%m%d")
    ws = ws or time.strftime("%Y%m%d", time.localtime(
        time.mktime(time.strptime(st["last_success"], "%Y%m%d")) - 2 * 86400))
    periods = recent_periods(we)
    days = days_between(ws, we)
    act = compute_active(codes, ws, we)      # 仅供无 vip 的 fina_audit
    vip_apis = [a for a in apis if a in VIP_MAP]
    est = len(vip_apis) * len(periods) * 1.5 + len(days) \
        + (len(act["active"]) if "fina_audit" in apis else 0)
    log(f"增量 报告期 {periods}  dd窗口 {ws}~{we}({len(days)} 日)  "
        f"audit 标的集 A={len(act['A计划'])} B={len(act['B去年同期'])} "
        f"C={len(act['C新标的'])}  预估 ~{est:.0f} 请求")
    if dry_run:
        log("DRY-RUN 结束,未发请求")
        return

    result, total_fails = {}, 0
    for api in apis:
        rows_before = count_parquet_rows(FACT_ROOT / api)
        if api in VIP_MAP:
            frames, fails = [], 0
            for period in periods:
                try:
                    df = fetch_vip(api, period)
                    if not df.empty:
                        frames.append(df)
                    log(f"  [{api}] {period}: {len(df):,} 行")
                except Exception as e:
                    fails += 1
                    log(f"  [{api}] {period} FAIL {str(e)[:80]}")
            rows_after = merge_and_save(api, frames)
            log(f"[{api}] vip 按期全市场:库内 {rows_after:,} 行(新增 "
                f"{rows_after-rows_before:,}) / 失败 {fails} 期")
        elif api == "disclosure_date":
            try:
                frames = fetch_dd_days(days)
                fails = 0
            except Exception as e:
                frames, fails = [], 1
                log(f"  [{api}] FAIL {str(e)[:80]}")
            rows_after = merge_and_save(api, frames)
            log(f"[{api}] 披露日窗口 {ws}~{we}:库内 {rows_after:,} 行(新增 "
                f"{rows_after-rows_before:,}) / 失败 {fails}")
        elif api == "fina_mainbz":
            log(f"[{api}] 无 vip 无公告日,日更跳过(月度 --force 覆盖)")
            rows_after, fails = rows_before, 0
        else:   # fina_audit 等无 vip 表:标的集 + 公告日窗口
            r = run_table(api, act["active"], window=(ws, we))
            rows_after, fails = r["new_rows"] + rows_before, r["fails"]
        result[api] = {"new_rows": rows_after - rows_before, "fails": fails}
        total_fails += fails

    st["history"].append({
        "run": time.strftime("%Y-%m-%d %H:%M"), "periods": periods,
        "window": [ws, we], "fails": total_fails,
        "new_rows": {a: r["new_rows"] for a, r in result.items()},
    })
    if total_fails == 0:
        # 零失败才前移窗口(不回退);有失败下次续拉同窗口
        st["last_success"] = max(st["last_success"], we)
    else:
        log(f"⚠️ {total_fails} 项失败,窗口不前移,下次运行将重新覆盖 {ws}~{we}")
    save_incr_state(st)
    added = {a: r["new_rows"] for a, r in result.items() if r["new_rows"]}
    log("增量完成:新增 " + (", ".join(f"{a}+{n}" for a, n in added.items())
                           if added else "0(各表无新增)"))


def register_views():
    """把 parquet 注册为业务层 lake 视图(幂等;2026-09-28 起原 minute_v2.duckdb 已退役)。

    🔴 2026-10-26 改（DEF-20261026-39）：原实现是**冻结年列表**
    （`glob("????.parquet")` → `read_parquet([...])`）⇒ 新一年文件落盘后视图永远读不到，
    而本脚本**在链外**且 tushare 凭据双死（官方 40101 / 代理 2002）⇒ 没人能重铸。
    现在委托 `落地\\财务视图重铸.py`（目录扫描 `read_parquet('dir/*.parquet')`，
    新文件自动可见），并保留本函数作为历史入口（行为等价于 `财务视图重铸.py` 的真铸档）。
    在役入口 = `财务免费源日更.py --重建视图`（挂日更链，不再依赖本脚本）。
    """
    import importlib.util as _ilu
    _p = str(Path(__file__).with_name("财务视图重铸.py"))
    _sp = _ilu.spec_from_file_location("_fv_landing", _p)
    _fv = _ilu.module_from_spec(_sp)
    _sp.loader.exec_module(_fv)
    log("[视图] 委托 财务视图重铸.py（目录扫描；新一年文件自动可见）")
    rc = _fv.apply()
    if rc != 0:
        log(f"[视图] 重铸未全部通过（rc={rc}），见上方明细")
    return rc


def arg(name, cast=str):
    if name in sys.argv:
        return cast(sys.argv[sys.argv.index(name) + 1])
    return None


def main():
    # 🔴 **退役守卫（2026-10-19，缺陷单 DEF-20261019-04 收尾批）**
    #    ① 它是 **tushare 死通道**（官方 40101 / 自建代理 token 已过期）⇒ 一行也取不到；
    #    ② 它**不在任何执行链**：财务九表现在由 `财务免费源日更.py`（通达信 gpcw，已落原始层
    #       `gpcw` 域）→ `财务时点事件落地.py` 供给；`财务指标工厂.py` 再从 lake 派生。
    #    ③ 它还会 `register_views()` 直接建 biz 视图（绕开派生链）—— 跑一次就改口径。
    #    ⇒ 默认拒绝执行（rc=2）；确要按旧口径跑加 `--force-legacy`。
    if "--force-legacy" not in sys.argv:
        log("bad_args: 本脚本已退役（2026-10-19）—— tushare 死通道且不在任何执行链。"
            "替代入口：落地\\财务免费源日更.py（已落原始层 gpcw）+ 落地\\财务时点事件落地.py；"
            "风险警告：本脚本 register_views() 绕开派生链直接建 biz 视图，跑一次就改口径；"
            "确要按旧口径跑，加 --force-legacy")
        return 2
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    if "--注册视图" in sys.argv:
        register_views()
        # 数据写方钩子：让 backup auto 判断要不要打快照（锚点变了才打）
        notify_backup()
        return
    apis = list(_TABLES)          # 表清单正本 = 财务规则.py::TABLES
    if "--表" in sys.argv:
        apis = [a.strip() for a in
                sys.argv[sys.argv.index("--表") + 1].split(",") if a.strip()]
        bad = [a for a in apis if a not in FIELDS]
        if bad:
            sys.exit(f"未知表名: {bad},可选: {list(_TABLES)}")
    codes = all_codes()
    if "--limit" in sys.argv:
        codes = codes[:int(sys.argv[sys.argv.index("--limit") + 1])]
    t0 = time.time()
    if "--增量" in sys.argv:
        run_incremental(codes, apis, dry_run="--dry-run" in sys.argv,
                        ws=arg("--起"), we=arg("--止"))
    else:
        log(f"标的 {len(codes)} 只 × {len(apis)} 表,并发 {JOBS}")
        for api in apis:
            run_table(api, codes,
                      patch="--补漏" in sys.argv, force="--force" in sys.argv)
    register_views()
    log(f"全部完成,总耗时 {time.time()-t0:.0f}s")
    # 数据写方钩子：让 backup auto 判断要不要打快照（锚点变了才打）
    notify_backup()


if __name__ == "__main__":
    # CLI 守卫（2026-09-30 CLI 审计 P0-2）：-h/--help 打印用法退出 0；未知旗标 bad_args 退出 2
    # （此前既不认 --help、也不拦未知参数，传 --help 会直接执行主流程）
    import os as _os_cli, sys as _sys_cli
    _sys_cli.path.insert(0, _os_cli.path.dirname(_os_cli.path.dirname(_os_cli.path.abspath(__file__))))
    from _cli import guard_argv as _guard_argv
    _guard_argv(_KNOWN_FLAGS, __doc__, value_flags=('--limit', '--表', '--起', '--止'), command='财务数据落地',
                allow_positional=False)
    # 🔴 `sys.exit(...)` 不能省（2026-10-19 实测）：原写法 `_LOG.run(main)` **丢掉 main 的返回值**
    #    ⇒ 无论 main 返回 2（bad_args）还是 1（失败），进程退出码恒 0 —— "退役守卫判 rc=2"这类
    #    结论**在 shell/编排器眼里根本看不见**（同类盲区：`落地回归.py` 只跑 `--self-test`）。
    sys.exit(_LOG.run(main))