//! 撮合引擎 —— 方案 §5.3 执行语义（三方对齐）+ §4 稀疏事件设计。
//!
//! 时序（Nautilus 三阶段定序的简化版，方案 §3.1 借鉴）：
//!   A 计划：为每个决策找成交 bar（决策 T 的下一根起试，约束不过则顺延，最多 defer_max）
//!   B 排序：按**成交时点**全局排序（同刻按决策时点）—— 资金竞争的顺序 = 成交时点顺序
//!   C 执行：依次过 sim_core::portfolio（费用/T+1/FIFO 全部走口径层，本文件不重算）
//!
//! 约束（方案 §5.3）：停牌/涨跌停 → 顺延 ≤3 次后放弃；T+1 可卖不足与资金不足 → 拒单
//!（这两类是策略自身的时序/资金错误，顺延会改变策略语义）。
//!
//! 稀疏性：只在"有决策的 bar"处取数（Store 按需查 parquet），1min 全市场可跑。
//!
//! **价格口径（2026-09-29 信号/撮合分离）**：一切**绝对量**路径（撮合成交价、涨跌停判定、
//! 成交金额/费用、持仓市值）一律走**原始价** —— 经 `Bar::exec_open()/exec_close()` 取值
//! （bars 带 raw_* 列 = 原始价；无 raw 列的旧快照回退信号价，逐位一致）。
//! 价格类**信号**判断（pct_chg 阈值/突破/均线）不在这里：由上游 Python 用**后复权**价算好写进
//! decisions（后复权历史不变 → 可复现），引擎只消费 action/qty/frac/prio，绝不拿价格重算信号。
//!
//! **除权除息会计层（2026-09-29，③-3）**：撮合改走原始价后，除权日真实价按除权参考价跳变
//!（10 送 10：20 → 10），股数/现金不调整就会**凭空跳空腰斩**。引擎消费
//! `fact\xdxr`（D 盘事实层；`crate::ca`）在每个交易日推进前调整持仓：分红入现金、配股（现金不足放弃）、
//! 送转翻股数并摊薄成本；同日涨跌停基准改用**除权参考价**（否则正常除权日被判成跌停）。
//! 事件表缺失/该股无事件 → 空表，行为与改造前**逐位一致**（`Cfg::xdxr` 默认 None）。
use std::collections::HashMap;

use serde_json::json;
use sim_core::portfolio::Pf;
use sim_core::rules;

use crate::ca::{AppliedCa, CaReport, CaTable};
use crate::input::{Bar, Decision, Store};

/// 成交时点口径（方案 §5.3）。批量默认 NextOpen（最保守）；Close = 对齐 sim_train：
/// 它的 buy/sell 用「当前已揭示 bar 的 close」定价并对**当根**做约束判定。
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum FillMode {
    /// 决策 T → T+1 首根 open 成交（默认）
    NextOpen,
    /// 决策 T → T+1 首根 close 成交（日线 bars 上 = T+1 收盘价；择时空间双基准的
    /// 「收盘买」端 —— 与 NextOpen 的差别只在成交价，成交 bar 查找口径相同）
    NextClose,
    /// 决策 T → 当根 close 成交 + 当根约束判定（与 sim_train 单标的回放同口径）
    Close,
}

#[derive(Debug, Clone)]
pub struct Cfg {
    pub capital: f64,
    /// 每次买入投入现金的比例（0<fr<1）；卖出 = 卖出该标的全部可卖（T+1 后）
    pub size_fraction: f64,
    /// 停牌/涨跌停顺延上限（默认 3，方案 §5.3；对齐 sim_train 时应设 0 —— 它是拒单而非顺延）
    pub defer_max: u32,
    pub limit_tol: f64,
    pub fill_mode: FillMode,
    /// 卖出侧成交时点（None = 跟随 fill_mode）——对齐 CHESHI 口径：买 T+1 开盘、卖触发日收盘
    pub sell_fill: Option<FillMode>,
    /// 持仓槽位上限（机制：0 = 不限；数字由策略给 —— manage 契约 §2）
    pub max_positions: usize,
    /// 状态三件套输出目录（Some 即输出：trades/positions/equity parquet）
    pub emit_state: Option<String>,
    /// 除权除息事件表（`fact\xdxr` 目录或单个 .parquet；None = 不启用会计层，
    /// 行为与改造前逐位一致）。路径不存在 → 静默降级为"无事件"。
    pub xdxr: Option<String>,
    /// A 股成本覆盖（键 = commission_rate / min_commission / stamp_tax / slippage_bp）。
    /// **None = 用 sim_core::portfolio::defaults**（= 改造前行为，逐位不变）；
    /// Some 时只覆盖给到的键、其余仍走 defaults（由 pf_of 的 and_then 兜底）。
    /// 用途：成本压力测试（真引擎重放）与无成本对拍（2026-10-12）。
    pub fees: Option<serde_json::Value>,
    /// 风控配置（P2，2026-10-19）。**None = 不启用 ⇒ 行为与改造前逐位一致**。
    /// 只做「停」与「拒」，不做「自动平仓」—— 老板 2026-10-19 拍板：急停只停开仓 + 告警。
    pub risk: Option<RiskCfg>,
    /// 账户续跑源（P3 地基，2026-10-19）：`account.json` 路径（`Pf::snapshot_full` 的全精度
    /// dump）。**None = 从零开始（旧行为逐位不变）**。
    ///
    /// 语义：把该账户当作本次运行的**起点**（cash / 批次持仓 / 累计费用 / 已实现盈亏），
    /// 历史成交**不带入**（本次只报本次产生的成交）。
    /// 用途：把长区间切成数段、段间用真实账户推进 ⇒ 策略在每段都能看到**真账户**
    ///（而不是 `pipeline` 现行"幻想试跑态 + 冻结参考态"那套开环近似）。
    pub resume_from: Option<String>,
    /// 运行结束时把**全精度**账户写到这里（`account.json`），供下一段 `resume_from`。
    pub emit_account: Option<String>,
    /// **行情截断**（P6 模拟盘，2026-10-19）：只处理 `bar.date <= as_of` 的 bar
    /// （等价于"把 bars 快照截断到今天"，但不用复制文件）。**None = 不截断（旧行为逐位不变）**。
    ///
    /// 为什么需要它：逐日推进时若给引擎**全量** bars，T 日那一次运行里 T 日决策可以直接
    /// 匹配到 T+2 的 bar 成交（顺延），而账户只推进到 T ⇒ 时序错乱
    ///（实测 3 个月窗口：46 vs 35 笔、费用差 18 倍）。
    pub as_of: Option<String>,
    /// **挂单读入**（P6）：上一段未成交的决策（JSON 数组），与本次决策合并处理。
    /// 与 `as_of` 配合才有意义：截断后"决策后无可用 bar"的单子会输出到 `pending_out`，
    /// 次日读回来继续找成交 bar —— 这就是模拟盘需要的**挂单跨日**。
    pub pending_in: Option<String>,
    /// **挂单写出**（P6）：本次仍未成交（`决策后无可用 bar（区间末端）`）的决策写到这里。
    /// 每项带 `attempts`（已挂次数）：`> defer_max` 的**不再写出**（记 rejects，防无限挂单）。
    pub pending_out: Option<String>,
}

/// **未建模清单（A 股 / ETF 共用一套引擎）—— 口径近似必须显式回显，不许沉默。**
///
/// 为什么必须有（DEF-20261110-59，2026-11-11）：A 股/ETF 的已知近似此前只写在源码注释里
/// （`sim_core/src/rules.rs:1-2` 自己就写着「ST 5% 未建模」），**产物里一个字都没有**
/// ⇒ 读回测报告的人会把「ST 封板判定错」「过户费漏算」当成已精确建模，直接写进投资结论。
/// 这是本项目自己认定的最怕的失效形态（silent）。
///
/// 返回**本轮实际适用**的条目（例：没挂除权事件表时才报「分红送转未计入」）。
/// 🔴 三域清单**语义不同、不许互相抄**（完整说明见 `engine_fut.rs` 的同一段注释）：
///   · A 股 / ETF → 本函数（产物 `unmodeled`，顶层数组）
///   · 期货       → `engine_fut.rs`（产物 `fut.unmodeled`）
///   · 加密       → `engine_crypto.rs` / `main.rs`（产物 `crypto.costs.unmodeled`）
pub fn unmodeled(cfg: &Cfg) -> Vec<String> {
    let mut v: Vec<String> = vec![
        // ① ST / *ST 的 5% 涨跌停：**口径已建模、引擎还没接线**（露出"缺哪一样输入"，不是"忘了做"）——
        //    2026-12-01（DEF-20261110-75）：`sim_core::rules::limit_pct_of` 已按**名称**判 ST
        //    （主板/中小板 5%，创业板/科创板/北交所不降档，夹具见 rules.rs），但引擎侧**没有逐日
        //    ST 状态**（`biz` 侧没有历史 ST 标记列；拿当前名判历史 = 前视）⇒ 实际仍走
        //    `limit_pct` 的代码段口径（10/20/30%），ST 股 5% 的涨停/跌停被当成「还没到 10%」。后果双向：5% 涨停
        //    被当成"还没到 10%" ⇒ 封板日仍判可成交（买进实盘买不到的票）；
        //    5% 跌停被当成未跌停 ⇒ 卖出实盘卖不掉的票。
        "**ST / *ST 的 5% 涨跌幅未接线**（口径已建模）：`sim_core::rules::limit_pct_of` 已支持按名称判 \
         ST（主板/中小板 5%；创业板/科创板 20%、北交所 30% 不降档；夹具见 `rules.rs`），\
         但**引擎没有逐日 ST 状态输入**（`biz` 层无历史 ST 标记列；用当前名判历史属前视）\
         ⇒ 本轮回测仍按 `limit_pct` 的代码段口径（10/20/30%）判封板：ST 股 5% 的涨停/跌停被当成\
         「还没到 10%」，封板日照判可成交（买进实盘买不到的票、卖掉实盘卖不掉的票）。\
         **2026-12-02（DEF-20261201-07）**：PIT 版 `sim_core::rules::limit_pct_pit` 已就绪且 \
         **fail-closed**（三要素 `board`/`is_st_on_date`/`list_date` 缺一 ⇒ 判不了，绝不退回代码段猜；\
         夹具 4 例含「缺 ST 不许猜 10%」的变异红例），接线只差**逐日 ST 名单这条数据通道**。"
            .into(),
        // ② 过户费：成本四件套（`sim_core::portfolio::defaults`）= 佣金/最低佣金/印花税/滑点，
        //    **没有 transfer_fee 这个键** ⇒ 沪市过户费完全没进成本。
        "**过户费未建模**：成本模型只有四项（`commission_rate` / `min_commission` / \
         `stamp_tax` / `slippage_bp`，正本 `sim_core::portfolio::defaults`），\
         **没有过户费这一项** ⇒ 沪深过户费（按成交金额双向、费率随市场调整）完全未计入；\
         量级小于印花税，但方向上系统性低估成本。"
            .into(),
        // ③ 新股上市初期无涨跌幅限制：口径已建模（`limit_pct_of` 收 `list_age_days` ⇒ None，
        //    配 `bar_flags_opt` 只判停牌），但**引擎没有上市日输入** ⇒ 仍按板块常态限幅判。
        //    2026-12-02（DEF-20261201-07）：上市日与板块**数据已有**（`biz.stock_universe` 的
        //    `list_date` 5,904 只全非空、`market` 五档），缺的只是引擎加载这张表。
        "**新股上市初期无涨跌幅限制未接线**（口径已建模）：`sim_core::rules::limit_pct_of` \
         已支持 `list_age_days < 5 ⇒ None`（无涨跌幅限制，配 `bar_flags_opt` 只判停牌；夹具见 \
         `rules.rs`），但**引擎没有上市日输入** ⇒ 上市首日与科创板/创业板前 5 日仍按板块常态限幅\
         判定，可能把「本可成交的大幅波动日」误判成封板拒单；主板新股首日 44% 口径亦未建模。\
         **2026-12-02（DEF-20261201-07）**：数据侧已具备（`biz.stock_universe.list_date` 全非空、\
         `market` 五档），PIT 版 `limit_pct_pit` 已就绪，缺的只是引擎加载该表。"
            .into(),
        // ④ 封板判定本身是"收盘价比值"近似，没有逐日交易所涨跌停价。
        "**封板判定为近似**：`bar_flags` 用「收盘 / 前收 − 1 触及板块限幅 ± `limit_tol`（0.002）」\
         判涨停/跌停，**没有逐日交易所涨跌停价表** ⇒ ①除权日前后未复权价差、②盘中触板但收盘\
         打开、③涨跌停价按分钱取整 三种情形都会误判（前两种已被 `--xdxr` 会计层与\
         `defer_max` 顺延机制部分吸收，取整误差未处理）。"
            .into(),
        // ⑤ 分红个税：按持股期限差异化征收，成本模型无该档。
        "**分红个税未建模**（按持股期限差异化征收：1 年内 10%、1 个月以内 20% 的红利税）\
         ⇒ 高股息策略的税后收益被系统性高估。"
            .into(),
    ];
    // ⑥ 除权除息会计层：没挂事件表 ⇒ 份额折算/分红当日市值凭空跳空（**本轮实际状态**，
    //    不是笼统的"可能未建模"）。
    match cfg.xdxr.as_deref() {
        Some(p) if std::path::Path::new(p).exists() => {}
        Some(p) => v.push(format!(
            "**除权除息会计层未生效**：`--xdxr {p}` 指向的路径**不存在** ⇒ 引擎已静默降级为\
             「无事件」，送转/分红当日持仓市值凭空跳空（该降级本身是可观测的，但只在\
             `corporate_actions.events_loaded=0` 里看得出来）。"
        )),
        None => v.push(
            "**除权除息会计层未启用**：本次没给 `--xdxr` ⇒ 送转/分红不计入（持仓市值在除权日\
             凭空跳空）。正本 `sources.py` 的 `DomainSpec.ca_events` 在 A 股/ETF 两域都给了\
             缺省路径，管线正常装配时不会出现这一条。"
                .into(),
        ),
    }
    v
}

/// 风控配置（P2）。所有阈值都是**比例**（0,1]，由调用方显式给；缺省 None = 该条不启用。
///
/// 设计取舍（2026-10-19，见 `工作区\策略层架构调整_20261019\策略层架构评估_20261019.md`）：
/// - **落在引擎内**：只有引擎在顺序撮合时有真实 cash/持仓/成交价，
///   Python 管线拿到的账户是幻想试态 ⇒ 在那里做急停等于用假账本风控。
/// - **只停开仓**：触发后 buy 一律拒单、sell 照常；不自动平仓（会与"零止损零止盈"类
///   策略的出场契约冲突，且 A 股 T+1 当日也卖不掉）。
/// - **估值口径 = mark-to-last-fill**（最后一次成交价），不是当日收盘 —— 因为主循环只走过
///   决策点，拿不到"每日收盘"；用成交 bar 的 close 会引入**前视**（NextOpen 模式下成交 bar
///   的 close 在次日收盘）。产物里显式回显 `risk.equity_basis`，不藏这个近似。
#[derive(Debug, Clone, Default, PartialEq)]
pub struct RiskCfg {
    /// 单票名义暴露 / 权益 上限
    pub max_symbol_exposure_pct: Option<f64>,
    /// 组合总名义暴露 / 权益 上限
    pub max_total_exposure_pct: Option<f64>,
    /// 组合回撤急停：权益自峰值回撤超过该比例 ⇒ 停止开仓（只停买，不停卖）
    pub max_drawdown_stop_pct: Option<f64>,
    /// 单日开仓笔数上限（防抖 / 防信号爆炸）
    pub max_entries_per_day: Option<usize>,
}

impl RiskCfg {
    /// 从 JSON 对象解析；未知键 / 越界值一律 **fail-closed 报错**（bad_args 语义）。
    pub fn from_json(v: &serde_json::Value) -> Result<Self, String> {
        let obj = v
            .as_object()
            .ok_or_else(|| "bad_args: --risk-config 须是 JSON 对象".to_string())?;
        let mut cfg = RiskCfg::default();
        let mut unknown: Vec<&str> = Vec::new();
        let pct = |k: &str, val: &serde_json::Value| -> Result<f64, String> {
            let f = val
                .as_f64()
                .ok_or_else(|| format!("bad_args: risk.{k} 须为数字"))?;
            if !(f.is_finite() && f > 0.0 && f <= 1.0) {
                return Err(format!("bad_args: risk.{k} 须在 (0,1]，实际 {f}"));
            }
            Ok(f)
        };
        for (k, val) in obj {
            match k.as_str() {
                "max_symbol_exposure_pct" => cfg.max_symbol_exposure_pct = Some(pct(k, val)?),
                "max_total_exposure_pct" => cfg.max_total_exposure_pct = Some(pct(k, val)?),
                "max_drawdown_stop_pct" => cfg.max_drawdown_stop_pct = Some(pct(k, val)?),
                "max_entries_per_day" => {
                    let n = val.as_u64().ok_or_else(|| {
                        "bad_args: risk.max_entries_per_day 须为非负整数".to_string()
                    })?;
                    cfg.max_entries_per_day = Some(n as usize);
                }
                other => unknown.push(other),
            }
        }
        if !unknown.is_empty() {
            // 拼错键 ⇒ 静默失效是本项目反复踩过的坑，这里必须报错
            return Err(format!(
                "bad_args: --risk-config 出现未知键 {unknown:?}（可用：max_symbol_exposure_pct / \
                 max_total_exposure_pct / max_drawdown_stop_pct / max_entries_per_day）"
            ));
        }
        Ok(cfg)
    }

    /// 是否一条规则都没开（开了也是无操作 ⇒ 走旧路径）
    pub fn is_empty(&self) -> bool {
        self.max_symbol_exposure_pct.is_none()
            && self.max_total_exposure_pct.is_none()
            && self.max_drawdown_stop_pct.is_none()
            && self.max_entries_per_day.is_none()
    }
}

/// 解析 `--risk-config` 的 JSON 文本（**空串 ⇒ None = 不启用**，旧行为逐位不变）。
///
/// 给了空对象 `{}` 会报错而不是静默不启用 —— "传了配置但没生效"是本项目反复踩的坑
/// （拼错键、空对象、默认值覆盖），这里一律 fail-closed。
pub fn parse_risk_cfg(s: &str) -> Result<Option<RiskCfg>, String> {
    let t = s.trim();
    if t.is_empty() {
        return Ok(None);
    }
    let v: serde_json::Value = serde_json::from_str(t)
        .map_err(|e| format!("bad_args: --risk-config 不是合法 JSON: {e}"))?;
    let cfg = RiskCfg::from_json(&v)?;
    if cfg.is_empty() {
        return Err(
            "bad_args: --risk-config 是空对象（一条规则都没开）—— 要么不传该参数，要么给规则"
                .to_string(),
        );
    }
    Ok(Some(cfg))
}

/// 一次风控动作（可观测账：产物里能看见"这条被拦了、哪条规则拦的"）
#[derive(Debug, Clone)]
pub struct RiskEvent {
    pub time: String,
    pub date: String,
    pub ts_code: String,
    /// 规则名：halt / symbol_exposure / total_exposure / entries_per_day
    pub rule: &'static str,
    /// halt 触发时刻 / 每次拦单时刻
    pub detail: String,
}

/// 风控可观测账（未启用时全零；`enabled=false` 表示走的是旧路径）
#[derive(Debug, Default, Clone)]
pub struct RiskReport {
    pub enabled: bool,
    /// 权益口径：mark-to-last-fill（见 `RiskCfg` 注释）
    pub equity_basis: &'static str,
    pub rejects: usize,
    pub halted_at: Option<String>,
    pub events: Vec<RiskEvent>,
    pub equity_peak: f64,
    pub equity_last: f64,
}

impl Default for Cfg {
    fn default() -> Self {
        Cfg {
            capital: 1_000_000.0,
            size_fraction: 0.95,
            defer_max: 3,
            limit_tol: rules::LIMIT_TOL,
            fill_mode: FillMode::NextOpen,
            sell_fill: None,
            max_positions: 0,
            emit_state: None,
            xdxr: None,
            fees: None,
            risk: None,
            resume_from: None,
            emit_account: None,
            as_of: None,
            pending_in: None,
            pending_out: None,
        }
    }
}

#[derive(Debug, Clone)]
pub struct Trade {
    pub decision_time: String,
    pub ts_code: String,
    pub time: String, // 成交 bar 时刻
    pub date: String,
    pub side: String,
    pub qty: i64,
    pub price: f64, // 成交价（open ± 滑点，由 Pf 内算）
    pub gross: f64,
    pub fee: f64,
    pub pnl: Option<f64>, // 卖出才有
    pub defers: u32,
    pub note: String,
}

#[derive(Debug, Clone)]
pub struct Reject {
    pub decision_time: String,
    pub ts_code: String,
    pub side: String,
    pub reason: String, // "顺延超限(停牌)" / "T+1 可卖不足" / "资金不足..." 等
}

#[derive(Debug)]
pub struct Summary {
    pub trades: Vec<Trade>,
    pub rejects: Vec<Reject>,
    /// 日级 [(date, 现金, 组合权益)]（全精度；manage 风控的权益输入）
    pub equity: Vec<(String, f64, f64)>,
    pub cash_final: f64,
    pub pf_fees: f64,
    /// 除权除息可观测账（事件表未启用/无事件时全零）
    pub ca: CaReport,
    /// 权益 mark「沿用上一根收盘」的 (标的×日) 次数 —— >0 表示持仓期内有标的当日无 bar
    /// （停牌/数据缺口），权益按 mark-to-last 估值。2026-10-01 新增，让该降级可见。
    pub equity_carry_days: usize,
    /// 权益横轴并入的**越界成交日**数 —— >0 表示有成交落在日线快照之外（双快照模式下
    /// 分钟窗越过日线窗的已知形状），这些成交原会静默漏账。2026-10-01 新增。
    pub equity_days_extended: usize,
    /// 状态三件套输出信息（emit_state 时）
    pub state: Option<crate::state::StateInfo>,
    /// 风控可观测账（P2；未启用时 `enabled=false`、全零 —— 旧行为逐位不变）
    pub risk: RiskReport,
    /// 续跑账户快照路径（P3；`cfg.emit_account` 给了才有）—— 全精度，见 `Pf::snapshot_full`
    pub account_path: Option<String>,
}

struct Planned {
    d: Decision,
    fill: Option<Bar>,
    defers: u32,
    giveup: Option<String>,
}

/// 撮合主循环（A 计划 → B 排序 → C 执行）。
///
/// `intraday`（双快照模式，Some 时启用）：分钟成交快照的内存序列 —— 成交 bar 只从它找
/// （决策 time 为分钟刻度；日线序列仅供权益/prev_close/持仓重放）。查不到即拒单，
/// 不静默回退日线（混价失真难发现，宁可显性拒单补窗）。两快照价格口径须一致
/// （Store::open_ex 已守门：一侧有 raw_* 一侧没有 → 拒绝，防涨跌停混算）。
pub fn run(
    store: &Store,
    intraday: Option<&HashMap<String, Vec<Bar>>>,
    cfg: &Cfg,
) -> Result<Summary, String> {
    // 🔴 **decisions 列白名单**（DEF-20261026-20）：契约外的列（`stop_loss` 之类）⇒ `bad_args`。
    //    修前：策略写 `0.15 AS stop_loss` 全链路无人读、也不报错 ⇒ 作者以为设了止损，
    //    实际那道止损不存在（实测把 15% 改 1% 再改关闭，三段读数**逐位相同**）。
    //    与下面那条「能力列消费矩阵」是**两套独立判据**（开放集合 vs 封闭集合）。
    crate::input::check_decision_contract_columns(store.decision_all_columns())?;
    // 🔴 **决策能力列消费矩阵**（DEF-20261026-08）：A 股不消费 `leverage` / `close_frac`
    //    （现货多头 + T+1，没有杠杆/部分平仓语义）⇒ 出现即 `bad_args`，不许"读进来不碰"。
    //    实测（2026-10-26 探针）：存量 A 股 `decisions_final.parquet` 都不带这两列 ⇒ 零误伤。
    crate::input::check_decision_columns(
        crate::input::DecisionDomain::AShare,
        &store.decision_columns(),
    )?;
    let mut decisions = store.decisions()?;
    // ---------- P6：挂单读入（`--pending-in`）----------
    // 上一段未成交的决策在这里接回来，与本段决策一起按 (time, ts_code, action DESC) 排序处理。
    // `attempts` 每次 +1；超过 `defer_max` 的不再续挂（记 rejects，防无限挂单）。
    if let Some(pin) = &cfg.pending_in {
        // 首日没有挂单文件 ⇒ 视为空（不是错误）；**文件存在但解析失败才报错**。
        let txt = if std::path::Path::new(pin).exists() {
            std::fs::read_to_string(pin)
                .map_err(|e| format!("bad_args: 读挂单文件失败 {pin}: {e}"))?
        } else {
            String::new()
        };
        if !txt.trim().is_empty() {
            let arr: Vec<serde_json::Value> = serde_json::from_str(&txt)
                .map_err(|e| format!("bad_args: 挂单文件不是 JSON 数组 {pin}: {e}"))?;
            for v in arr {
                let attempts = v
                    .get("attempts")
                    .and_then(serde_json::Value::as_u64)
                    .unwrap_or(0);
                // 🔴 上限 = `defer_max + 1`，不是 `defer_max`：一次跑的候选窗是
                //    **defer_max+1 个交易日**，逐日推进时每天只试 1 根 bar ⇒ 要挂满同样多天
                //    才等价。设成 defer_max 会少挂一天、静默丢单
                //    （2026-10-19 实测：35 笔基准只跑出 22 笔）。
                if attempts > u64::from(cfg.defer_max) + 1 {
                    continue; // 挂太久了：丢弃（不静默续挂）
                }
                let f = |k: &str| v.get(k).and_then(serde_json::Value::as_f64);
                let s = |k: &str| {
                    v.get(k)
                        .and_then(serde_json::Value::as_str)
                        .unwrap_or("")
                        .to_string()
                };
                decisions.push(Decision {
                    ts_code: s("ts_code"),
                    time: s("time"),
                    action: s("action"),
                    qty: f("qty").map(|x| x as i64),
                    frac: f("frac"),
                    weight: f("weight"),
                    // 契约 v7（2026-10-22）：挂单文件里带 leverage / close_frac 时原样保留 —
                    // A 股引擎不消费它们（无杠杆/部分平仓概念），只保证**字段不丢**
                    // （加密若将来接入挂单，语义已就位；缺字段 ⇒ None 与旧挂单逐位一致）。
                    leverage: f("leverage"),
                    close_frac: f("close_frac"),
                    prio: f("prio"),
                    reduce_only: v
                        .get("reduce_only")
                        .and_then(serde_json::Value::as_bool)
                        .unwrap_or(false),
                    // 契约 v8（2026-11-08 / DEF-20261108-03）：腿标签只在**加密**引擎消费。
                    // A 股现货是单腿（无杠杆/无做空）⇒ 挂单里即便带 `leg` 也不使用；
                    // 消费矩阵（`input::DECISION_FIELD_SPECS`）会在入口就拒绝 A 股决策文件带该列。
                    leg: None,
                    // 契约 v9（2026-11-10 / B5）：价格触发型出场价位只在**加密**引擎消费
                    // （且必须配 `--bar-path`）；A 股/期货挂单里即便带也原样丢弃，
                    // 由入口的消费矩阵（`input::DECISION_FIELD_SPECS`）负责拒单。
                    stop_px: None,
                    tp_px: None,
                    // 契约 v10（2026-11-25）：订单类型/限价/触发价/tif 只在**加密**引擎消费；
                    // A 股挂单里即便带也原样丢弃，由入口的消费矩阵
                    // （`input::DECISION_FIELD_SPECS`）负责拒单。
                    order_type: None,
                    limit_px: None,
                    trigger_px: None,
                    tif: None,
                    // 成交回报要继续用**原始**决策时间（见 Decision::orig_time）
                    orig_time: v
                        .get("orig_time")
                        .and_then(serde_json::Value::as_str)
                        .map(str::to_string)
                        .or_else(|| Some(s("time"))),
                });
            }
            decisions.sort_by(|a, b| {
                a.time
                    .cmp(&b.time)
                    .then_with(|| a.ts_code.cmp(&b.ts_code))
                    .then_with(|| b.action.cmp(&a.action))
            });
        }
    }
    if decisions.is_empty() && cfg.as_of.is_none() {
        return Err("rejected: 决策序列里没有 buy/sell 事件".into());
    }
    // P6 逐日推进（给了 `--as-of`）：某天**既没有新决策、也没有挂单**是合法的"空推进"——
    // 仍要输出权益与账户快照，否则调用方没法把日历连续推进下去。
    // 一次载入决策涉及标的的 bar（内存二分找候选；上限 = 内存安全阀）
    // 挂单标的也要载入 bar（`decisions` 视图只含决策文件，不含 pending_in 读进来的）
    let extra_codes: Vec<String> = {
        let mut v: Vec<String> = decisions.iter().map(|d| d.ts_code.clone()).collect();
        v.sort_unstable();
        v.dedup();
        v
    };
    let mut bars_mem = store.load_bars_default(&extra_codes)?;
    // ---------- P6：日线行情截断（`--as-of`）----------
    // 只保留 `bar.date <= as_of`：逐日推进时不给引擎"未来的 bar"，否则 T 日决策会直接
    // 匹配到 T+2 的成交 bar（顺延），而账户只推进到 T ⇒ 时序错乱。
    if let Some(as_of) = &cfg.as_of {
        for v in bars_mem.values_mut() {
            let n = v.partition_point(|b| b.date.as_str() <= as_of.as_str());
            v.truncate(n);
        }
    }
    let empty: Vec<Bar> = Vec::new();

    // ---------- 除权除息事件表（缺失 → 空表 = 无事件，旧行为逐位一致） ----------
    // 只保留决策涉及的标的：其余标的事件与组合会计无关（决策序列是持仓的唯一来源）
    let table = CaTable::new(crate::ca::filter_codes(
        crate::ca::load(cfg.xdxr.as_deref())?,
        store.codes(),
    ));
    let mut ca_report = CaReport {
        events_loaded: table.len(),
        path: cfg.xdxr.clone().unwrap_or_default(),
        ..CaReport::default()
    };
    // 已生效的应用流水（权益曲线与状态重放同源消费，避免各自重判配股参与）
    let mut ca_applied: Vec<AppliedCa> = Vec::new();
    // 🔴 除权游标的**初值在重建账户之后**才定（见下方 `ca_idx`）：
    //    续跑时必须从 `as_of` 之后开始 —— 2026-10-19 实测事故：不跳会把持有期之前的
    //    历史送转/分红全部重放到续跑持仓上，100 股被 105 次送转放大成 8727 股、
    //    期末现金从 10 万虚增到 129 万，而引擎照常 rc=0 出报表。

    // ---------- A 计划：找成交 bar（含顺延） ----------
    let mut plans: Vec<Planned> = Vec::with_capacity(decisions.len());
    for d in decisions {
        let bars: &Vec<Bar> = match intraday {
            Some(m) => m.get(&d.ts_code).unwrap_or(&empty),
            None => bars_mem.get(&d.ts_code).unwrap_or(&empty),
        };
        // 二分取候选起点（String 比较与原生类型在 ISO 格式下同序）：
        // close = 决策时点即 bar 时点 → 取含当根（>=）；next_open/next_close = 严格晚于（>）
        let fm = if d.action == "sell" {
            cfg.sell_fill.unwrap_or(cfg.fill_mode)
        } else {
            cfg.fill_mode
        };
        let start = match fm {
            FillMode::Close => bars.partition_point(|b| b.time.as_str() < d.time.as_str()),
            FillMode::NextOpen | FillMode::NextClose => {
                bars.partition_point(|b| b.time.as_str() <= d.time.as_str())
            }
        };
        // 候选窗截断到「决策次日起 defer_max+1 个**不同交易日**」：
        // defer_max 语义恒为顺延**天数**（日线一天一根 = 旧行为逐位一致；
        // 分钟频同日多根全窗可试，跨日才 +1 —— 按根数计会把 3 天缩成 15 分钟）。
        let mut end = start;
        let mut days = 0usize;
        let mut last_date = String::new();
        while end < bars.len() {
            if bars[end].date != last_date {
                days += 1;
                last_date = bars[end].date.clone();
                if days > cfg.defer_max as usize + 1 {
                    break;
                }
            }
            end += 1;
        }
        let cands = &bars[start..end];
        let mut fill: Option<Bar> = None;
        let mut defers = 0u32;
        let mut giveup: Option<String> = None;
        let mut last_reason: Option<String> = None;
        let mut day_idx = 0usize;
        let mut last_date = "";
        for bar in cands.iter() {
            if bar.date != last_date {
                day_idx += 1;
                last_date = &bar.date;
            }
            let prev = store.prev_day_close(&d.ts_code, &bar.date);
            let limit = rules::limit_pct(&d.ts_code, None);
            // 除权日（当日有该股除权除息事件）：涨跌停基准改用**除权参考价**。
            // 否则 10 送 10 当天「原始价腰斩」会被判成跌停 → 卖出被误拦（会计层与撮合必须同口径）；
            // 次日基准恢复前一交易日收盘（事件只作用于除权日当天）。
            let prev = {
                let evs = table.on(&d.ts_code, &bar.date);
                match prev {
                    Some(p) if !evs.is_empty() => Some(crate::ca::ex_ref_price(p, evs)),
                    other => other,
                }
            };
            // 涨跌停判定**两侧同口径 = 原始价**：当根用撮合视图收盘（exec_close），基准用原始价
            // 日收盘（prev_day_close 亦为原始价）。若一侧用后复权价（差 adj_factor 倍）→ 荒谬涨跌幅
            //（除权日尤甚：后复权 -42% vs 原始价 +15% 这种），会把能成交的判成封板、或反之。
            let flags = rules::bar_flags(
                bar.vol.map(|v| v as i64),
                Some(bar.exec_close()),
                prev,
                limit,
                cfg.limit_tol,
            );
            match rules::block_reason(&d.action, &flags) {
                None => {
                    fill = Some(bar.clone());
                    defers = day_idx as u32 - 1; // 跨日数-1：当日成交=0（与旧根数口径日线一致）
                    last_reason = None;
                    break;
                }
                Some(reason) => {
                    last_reason = Some(reason.to_string()); // 窗内继续试下一根（同日不计数）
                }
            }
        }
        if fill.is_none() {
            // 拒单消息三分（与旧实现逐字对齐）：无候选 / 窗被区间末端截断 / 满窗全挡
            giveup = Some(if cands.is_empty() {
                "决策后无可用 bar（区间末端）".to_string()
            } else if days < cfg.defer_max as usize + 1 {
                last_reason.unwrap_or_else(|| "约束不过".into())
            } else {
                format!(
                    "{}（顺延 {} 次后放序）",
                    last_reason.unwrap_or_else(|| "约束不过".into()),
                    cfg.defer_max
                )
            });
        }
        plans.push(Planned {
            d,
            fill,
            defers,
            giveup,
        });
    }

    // ---------- P6：挂单写出（`--pending-out`）----------
    // 只有"决策后无可用 bar（区间末端）"才续挂 —— 它正是 `--as-of` 截断造成的
    // 「今天还没到成交日」；顺延超限/T+1/资金不足属于**拒绝**，不该跨日重试。
    if let Some(pout) = &cfg.pending_out {
        let mut out: Vec<serde_json::Value> = Vec::new();
        for p in &plans {
            if p.fill.is_some() {
                continue;
            }
            let Some(g) = &p.giveup else { continue };
            if !g.contains("无可用 bar") {
                continue;
            }
            let prev = std::fs::read_to_string(pout)
                .ok()
                .and_then(|t| serde_json::from_str::<Vec<serde_json::Value>>(&t).ok())
                .unwrap_or_default();
            let attempts = prev
                .iter()
                .find(|v| {
                    v.get("ts_code").and_then(serde_json::Value::as_str) == Some(&p.d.ts_code)
                        && v.get("time").and_then(serde_json::Value::as_str) == Some(&p.d.time)
                        && v.get("action").and_then(serde_json::Value::as_str) == Some(&p.d.action)
                })
                .and_then(|v| v.get("attempts"))
                .and_then(serde_json::Value::as_u64)
                .unwrap_or(0);
            // 🔴 `time` 必须推进到**本次已试到的最后一天**（= as_of），不能保留原始决策时间：
            //    否则下次运行又从头试一遍已试过的 bar ⇒ `defer` 的跨日计数重复累计，
            //    决策被提前判"顺延超限"或被重复撮合（2026-10-19 实测：42 vs 35 笔、现金差 36 万）。
            let next_time = cfg.as_of.clone().unwrap_or_else(|| p.d.time.clone());
            out.push(serde_json::json!({
                "ts_code": p.d.ts_code, "time": next_time,
                // 🔴 保留**最初**的决策时间：挂单会被推进多轮，`p.d.time` 早已不是原始值
                "orig_time": p.d.orig_time.clone().unwrap_or_else(|| p.d.time.clone()),
                "action": p.d.action,
                "qty": p.d.qty, "frac": p.d.frac, "weight": p.d.weight,
                "prio": p.d.prio, "reduce_only": p.d.reduce_only,
                "attempts": attempts + 1,
            }));
        }
        std::fs::write(
            pout,
            serde_json::to_string_pretty(&out).unwrap_or_else(|_| "[]".into()),
        )
        .map_err(|e| format!("error: 挂单写出失败 {pout}: {e}"))?;
    }

    // ---------- B 按成交时点排序（无成交 bar 的放弃单排最后；同刻卖先于买 = 契约 v2） ----------
    let side_rank = |p: &Planned| -> u8 { if p.d.action == "sell" { 0 } else { 1 } };
    plans.sort_by(|a, b| {
        let ka = a
            .fill
            .as_ref()
            .map(|f| f.time.clone())
            .unwrap_or_else(|| "\u{ffff}".to_string());
        let kb = b
            .fill
            .as_ref()
            .map(|f| f.time.clone())
            .unwrap_or_else(|| "\u{ffff}".to_string());
        ka.cmp(&kb)
            .then_with(|| side_rank(a).cmp(&side_rank(b)))
            .then_with(|| a.d.time.cmp(&b.d.time))
            // 契约 v3（2026-09-29）：prio 深度选股 —— 同刻多买按 prio 升序先执行
            //（None=最后；决策文件无 prio 列/全 NULL 时与旧序逐位一致，向后兼容）
            .then_with(|| {
                a.d.prio
                    .unwrap_or(f64::INFINITY)
                    .total_cmp(&b.d.prio.unwrap_or(f64::INFINITY))
            })
            .then_with(|| a.d.ts_code.cmp(&b.d.ts_code))
    });

    // ---------- C 执行（统一现金池 = 单个 Pf，多标的 positions） ----------
    // 成本费率：cfg.fees 给了就用它（只覆盖给到的键），否则 None ⇒ pf_of 回落 defaults。
    // **不传 ⇒ 逐位不变**（2026-10-12 加开关时的硬约束）。
    let fees = cfg.fees.as_ref();
    let (mut pf, resume_as_of): (Pf, Option<String>) = match cfg.resume_from.as_deref() {
        None => (
            sim_core::portfolio::pf_of(&json!({}), cfg.capital, fees)?,
            None,
        ),
        Some(path) => resume_pf(path, cfg.capital, fees)?,
    };
    // 除权游标：事件按 (ex_date, ts_code) 升序、成交按 (time, ...) 升序 ⇒ 单指针推进。
    // **续跑时从 `as_of` 之后开始**（理由见上方事故注释）。
    let mut ca_idx = match resume_as_of.as_deref() {
        None => 0usize,
        Some(as_of) => table
            .ordered()
            .partition_point(|e| e.ex_date.as_str() <= as_of),
    };
    // 段初持仓（P3）：captured 在**任何成交之前**，供 state 三件套输出时植入起点。
    let initial_lots = pf.lots_dump();
    // 段初现金（P3）：权益曲线的现金起点必须是它（不是 `cfg.capital`）—— X1 修复，见 `daily_equity`。
    let seg_cash0 = pf.cash;
    let mut trades: Vec<Trade> = Vec::new();
    let mut rejects: Vec<Reject> = Vec::new();
    // 每笔成功成交后的**全精度**现金快照（权益曲线用它，不用 trades 的 round 值累计）
    let mut cash_log: Vec<(String, f64)> = Vec::new();
    // 撮合期净持仓（槽位判定用；与 Pf 账本独立，sim_core 零改动）
    let mut held: HashMap<String, i64> = HashMap::new();
    // `weight` 协议（P4）与风控共用的"最后成交价"——权益估算的 mark（无前视：只含已成交价）
    let mut last_px: HashMap<String, f64> = HashMap::new();
    // ---------- 风控状态（P2；cfg.risk=None ⇒ disabled，所有检查短路 ⇒ 旧行为逐位不变） ----------
    let mut risk = RiskRt::new(cfg.risk.clone());

    for p in &plans {
        // fill 是权威：有成交 bar 就执行；giveup 仅在无 fill 时作为拒单原因
        let Some(bar) = &p.fill else {
            rejects.push(Reject {
                decision_time: p.d.orig_time.clone().unwrap_or_else(|| p.d.time.clone()),
                ts_code: p.d.ts_code.clone(),
                side: p.d.action.clone(),
                reason: p.giveup.clone().unwrap_or_else(|| "无成交".into()),
            });
            continue;
        };
        // 除权除息：该股**除权日当天开盘前**调整持仓 —— 此处按成交时点顺序在当日首笔之前落定，
        // 由于计划已按成交时点全局升序，"当日首笔之前" 与 "开盘前" 等价（两笔之间无任何成交，
        // 现金池状态与开盘时相同）；配股的资金判定因此也发生在当日任何成交之前。
        // 事件日之后无成交时，游标停在此处，由收尾兜底推进到区间末（见下）。
        // 风控日切：结算上一日权益 → 更新峰值 → 判组合急停（未启用时内部立即 return，零副作用）
        risk.on_date(&bar.date, &pf, &held);
        drain_ca(
            &table,
            &mut ca_idx,
            &bar.date,
            &mut pf,
            &mut ca_report,
            &mut ca_applied,
            &mut cash_log,
        );
        let code = p.d.ts_code.as_str();
        let fm = if p.d.action == "sell" {
            cfg.sell_fill.unwrap_or(cfg.fill_mode)
        } else {
            cfg.fill_mode
        };
        // 撮合成交价 = **原始价**（真实成交价；`exec_*()` 在无 raw 列的旧快照上回退信号价 = 旧行为
        // 逐位一致）。手数（budget/price）、成交金额、费用、盈亏都以此为基数 —— 绝对量必须真实价，
        // 后复权价会差 adj_factor 倍。价格精度 round_n(_,4) 由 Pf 作用在这个价上（A 股真实精度 0.01 元）。
        let price = match fm {
            FillMode::Close => bar.exec_close(), // 当根收盘（滑点在 Pf 内）——对齐 sim_train buy/sell
            FillMode::NextOpen => bar.exec_open(), // 次根开盘（方案 §5.3 默认最保守）
            FillMode::NextClose => bar.exec_close(), // 次根收盘（双基准的「收盘买」端）
        };

        if p.d.action == "buy" {
            // 槽位机制（--max-positions；加仓不占新槽 —— 对齐 CHESHI「已在池不重复占位」语义）
            if cfg.max_positions > 0
                && held.get(code).copied().unwrap_or(0) <= 0
                && held_count(&held) >= cfg.max_positions
            {
                rejects.push(Reject {
                    decision_time: p.d.orig_time.clone().unwrap_or_else(|| p.d.time.clone()),
                    ts_code: p.d.ts_code.clone(),
                    side: "buy".into(),
                    reason: format!("仓位已满（max-positions={}）", cfg.max_positions),
                });
                continue;
            }
            // qty 协议（契约 v2）：显式股数走 lot 取整；缺省 = 旧语义（size_fraction × 可用现金）
            let qty = match p.d.qty {
                Some(n) => {
                    if n <= 0 {
                        rejects.push(Reject {
                            decision_time: p
                                .d
                                .orig_time
                                .clone()
                                .unwrap_or_else(|| p.d.time.clone()),
                            ts_code: p.d.ts_code.clone(),
                            side: "buy".into(),
                            reason: format!("qty 非法（须为正整数，实际 {n}）"),
                        });
                        continue;
                    }
                    let q = (n / pf.lot) * pf.lot;
                    if q <= 0 {
                        rejects.push(Reject {
                            decision_time: p
                                .d
                                .orig_time
                                .clone()
                                .unwrap_or_else(|| p.d.time.clone()),
                            ts_code: p.d.ts_code.clone(),
                            side: "buy".into(),
                            reason: format!("qty 非法（{n} 不足一手 {}）", pf.lot),
                        });
                        continue;
                    }
                    q
                }
                None => {
                    // ---------- 契约 v6（P4，2026-10-19）：**目标权重**协议 ----------
                    // 语义：本次买入让该标的市值达到 `权益 × weight`。与 `frac` 的差别：
                    // 分母是**权益**（不是现金）、且是**目标值**（不是增量）⇒ K 只等权组合
                    // 可直接写 `weight=1/K`，不会再出现"逐笔顺序扣减 ⇒ 权重几何递减"。
                    if let Some(w) = p.d.weight {
                        if !(0.0..=1.0).contains(&w) {
                            rejects.push(Reject {
                                decision_time: p
                                    .d
                                    .orig_time
                                    .clone()
                                    .unwrap_or_else(|| p.d.time.clone()),
                                ts_code: p.d.ts_code.clone(),
                                side: "buy".into(),
                                reason: format!("weight 非法（须在 [0,1]，实际 {w}）"),
                            });
                            continue;
                        }
                        let eq = equity_est(&pf, &held, &last_px, price);
                        let cur = held.get(code).copied().unwrap_or(0).max(0) as f64 * price;
                        let target = eq * w;
                        let delta = target - cur;
                        if delta <= 0.0 {
                            // 已达/超过目标权重 ⇒ 这条买入不成立（**不静默按 0.95 兜底**）
                            rejects.push(Reject {
                                decision_time: p
                                    .d
                                    .orig_time
                                    .clone()
                                    .unwrap_or_else(|| p.d.time.clone()),
                                ts_code: p.d.ts_code.clone(),
                                side: "buy".into(),
                                reason: format!(
                                    "目标权重已满足（target {:.2} ≤ 现有市值 {:.2}，weight {w}）",
                                    target, cur
                                ),
                            });
                            continue;
                        }
                        let q = ((delta / price / pf.lot as f64).floor() as i64) * pf.lot;
                        if q <= 0 {
                            rejects.push(Reject {
                                decision_time: p
                                    .d
                                    .orig_time
                                    .clone()
                                    .unwrap_or_else(|| p.d.time.clone()),
                                ts_code: p.d.ts_code.clone(),
                                side: "buy".into(),
                                reason: format!(
                                    "目标金额不足一手（需补 {:.2} 元 ÷ 价 {:.4} < {} 股）",
                                    delta, price, pf.lot
                                ),
                            });
                            continue;
                        }
                        q
                    } else {
                        // frac（契约 v2 修订）= 现金比例（策略化 size）；缺省 = cfg.size_fraction
                        let budget = match p.d.frac {
                            Some(f) => {
                                if !(0.0 < f && f <= 1.0) {
                                    rejects.push(Reject {
                                        decision_time: p
                                            .d
                                            .orig_time
                                            .clone()
                                            .unwrap_or_else(|| p.d.time.clone()),
                                        ts_code: p.d.ts_code.clone(),
                                        side: "buy".into(),
                                        reason: format!("frac 非法（须在 (0,1]，实际 {f}）"),
                                    });
                                    continue;
                                }
                                pf.cash * f
                            }
                            None => pf.cash * cfg.size_fraction,
                        };
                        let q = ((budget / price / pf.lot as f64).floor() as i64) * pf.lot;
                        if q <= 0 {
                            rejects.push(Reject {
                                decision_time: p
                                    .d
                                    .orig_time
                                    .clone()
                                    .unwrap_or_else(|| p.d.time.clone()),
                                ts_code: p.d.ts_code.clone(),
                                side: "buy".into(),
                                reason: format!(
                                    "资金不足：可用 {:.2} × {:.2} 不足一手（价格 {:.4}）",
                                    pf.cash,
                                    p.d.frac.unwrap_or(cfg.size_fraction),
                                    price
                                ),
                            });
                            continue;
                        }
                        q
                    }
                }
            };
            if let Some(reason) = risk.check_buy(&p.d, bar, price, qty, &pf, &held) {
                rejects.push(Reject {
                    decision_time: p.d.orig_time.clone().unwrap_or_else(|| p.d.time.clone()),
                    ts_code: p.d.ts_code.clone(),
                    side: "buy".into(),
                    reason,
                });
                continue;
            }
            match pf.buy(code, price, qty, &bar.time, "") {
                Ok(tr) => {
                    risk.on_fill(code, price);
                    last_px.insert(code.to_string(), price); // weight 协议的权益 mark
                    *held.entry(p.d.ts_code.clone()).or_insert(0) += qty;
                    trades.push(trade_from(&p.d, bar, p.defers, &tr));
                    cash_log.push((bar.date.clone(), pf.cash)); // 全精度现金
                }
                Err(e) => rejects.push(Reject {
                    decision_time: p.d.orig_time.clone().unwrap_or_else(|| p.d.time.clone()),
                    ts_code: p.d.ts_code.clone(),
                    side: "buy".into(),
                    reason: e,
                }),
            }
        } else {
            let avail = pf.sellable(code, Some(&bar.date));
            if avail <= 0 {
                rejects.push(Reject {
                    decision_time: p.d.orig_time.clone().unwrap_or_else(|| p.d.time.clone()),
                    ts_code: p.d.ts_code.clone(),
                    side: "sell".into(),
                    reason: format!("T+1 可卖不足：该标的当日无更早批次（决策 {}）", p.d.time),
                });
                continue;
            }
            // qty 协议（契约 v2）：显式股数 = 部分卖出（lot 取整、上限可卖）；
            // frac = 可卖量比例（相对**真实持仓** —— 部分止盈/缩仓的推荐表达）；缺省 = 全卖
            let qty = match p.d.qty {
                None => match p.d.frac {
                    None => avail,
                    Some(f) => {
                        if !(0.0 < f && f <= 1.0) {
                            rejects.push(Reject {
                                decision_time: p
                                    .d
                                    .orig_time
                                    .clone()
                                    .unwrap_or_else(|| p.d.time.clone()),
                                ts_code: p.d.ts_code.clone(),
                                side: "sell".into(),
                                reason: format!("frac 非法（须在 (0,1]，实际 {f}）"),
                            });
                            continue;
                        }
                        let q = (((avail as f64) * f / pf.lot as f64).floor() as i64) * pf.lot;
                        if q <= 0 {
                            rejects.push(Reject {
                                decision_time: p
                                    .d
                                    .orig_time
                                    .clone()
                                    .unwrap_or_else(|| p.d.time.clone()),
                                ts_code: p.d.ts_code.clone(),
                                side: "sell".into(),
                                reason: format!(
                                    "frac 非法（{avail} 股 × {f} 不足一手 {}）",
                                    pf.lot
                                ),
                            });
                            continue;
                        }
                        q.min(avail)
                    }
                },
                Some(n) => {
                    if n <= 0 {
                        rejects.push(Reject {
                            decision_time: p
                                .d
                                .orig_time
                                .clone()
                                .unwrap_or_else(|| p.d.time.clone()),
                            ts_code: p.d.ts_code.clone(),
                            side: "sell".into(),
                            reason: format!("qty 非法（须为正整数，实际 {n}）"),
                        });
                        continue;
                    }
                    let q = ((n / pf.lot) * pf.lot).min(avail);
                    if q <= 0 {
                        rejects.push(Reject {
                            decision_time: p
                                .d
                                .orig_time
                                .clone()
                                .unwrap_or_else(|| p.d.time.clone()),
                            ts_code: p.d.ts_code.clone(),
                            side: "sell".into(),
                            reason: format!("qty 非法（{n} 不足一手 {}）", pf.lot),
                        });
                        continue;
                    }
                    q
                }
            };
            match pf.sell(code, price, qty, &bar.time, "") {
                Ok(tr) => {
                    risk.on_fill(code, price); // 卖出价同样是"已知价"，用于日切估值
                    last_px.insert(code.to_string(), price);
                    *held.entry(p.d.ts_code.clone()).or_insert(0) -= qty;
                    trades.push(trade_from(&p.d, bar, p.defers, &tr));
                    cash_log.push((bar.date.clone(), pf.cash)); // 全精度现金
                }
                Err(e) => rejects.push(Reject {
                    decision_time: p.d.orig_time.clone().unwrap_or_else(|| p.d.time.clone()),
                    ts_code: p.d.ts_code.clone(),
                    side: "sell".into(),
                    reason: e,
                }),
            }
        }
    }

    // ---------- 日级权益曲线（现金 = 全精度快照；持仓 = trades 的整数 qty 按日 mark） ----------
    // 权益横轴 = 日线交易日 **∪ 越界成交日**（2026-10-01 全项目 review 修复）。
    // 双快照模式下分钟成交可以落在日线窗之外：`apps/strategy/sources.py` 的分钟窗 =
    // 决策日 + 41 交易日（给 15 到期 + 15 重试 + 3 defer + 8 缓冲留量，故意越过日线窗），
    // 而日线窗就是 `period` 原样。原实现只按日线交易日推进 → 越界成交**永不入账**：
    // 同一份 --json 里 `cash_final` 与 `equity_final` 差掉全部仓位资金、`max_drawdown=0`，
    // 且 rc=0 无任何提示。并入成交日后账平（越界日无日线 bar 时，持仓按 mark-to-last
    // 沿用最后可得收盘，见 `daily_equity`）。无越界成交时 days 逐位不变。
    let mut days = store.trading_days()?;
    let mut equity_days_extended = 0usize;
    if let Some(last) = days.last().cloned() {
        let mut extra: Vec<String> = trades
            .iter()
            .map(|t| t.date.clone())
            .filter(|d| d.as_str() > last.as_str())
            .collect();
        extra.sort();
        extra.dedup();
        equity_days_extended = extra.len();
        if equity_days_extended > 0 {
            days.extend(extra);
            days.sort();
            days.dedup();
            eprintln!(
                "[strategy] 提示：{equity_days_extended} 个成交日超出日线快照末交易日（{last}）—— \
                 已并入权益横轴（成交金额与持仓不再漏账）。如需覆盖完整持有期，请把回测 end \
                 提前或延伸日线窗口。"
            );
        }
    }
    // 🔴 P6：`--as-of` 必须同时截断**权益横轴**（2026-10-21 审查 X1 修复）。
    //    修前只截断了撮合用的 in-memory bars，而 `trading_days()` 读的是全量 bars ⇒
    //    模拟盘的 `state/equity.parquet` **含未来日期**（实测 `_cli_paper` 只推进到
    //    2026-06-05，权益表却排到 2026-08-31 = 快照末日）；管理侧的"当日权益"因此
    //    既可能取到未来行、又恒为初始资金。非 `--as-of` 运行（常规回测）逐位不变。
    if let Some(as_of) = &cfg.as_of {
        days.retain(|d| d.as_str() <= as_of.as_str());
    }
    // 收尾：最后一笔成交之后仍可能有除权日（持仓过节）→ 补推进到**权益横轴末交易日**为止，
    // 否则期末现金/权益会漏掉末尾除权日的分红；`ex_date > 区间末` 的未来事件按规格剔除。
    if let Some(last_day) = days.last() {
        drain_ca(
            &table,
            &mut ca_idx,
            last_day,
            &mut pf,
            &mut ca_report,
            &mut ca_applied,
            &mut cash_log,
        );
    }
    // 🔴 续跑段的权益横轴只覆盖**本段**（`> resume_as_of`）：修前每段都把整个 bars 窗口重放
    //    一遍 ⇒ 段 k 的曲线含段 k 之前的全部日期（但现金/持仓只是段 k 的）⇒ 合并时后段整段
    //    覆盖前段（2026-10-21 审查 X1）。非续跑（`resume_as_of=None`）时逐位不变。
    let days_seg: Vec<String> = match &resume_as_of {
        Some(a) => days
            .iter()
            .filter(|d| d.as_str() > a.as_str())
            .cloned()
            .collect(),
        None => days.clone(),
    };
    let mut equity_carry_days = 0usize;
    let equity = daily_equity(
        store,
        &days_seg,
        &cash_log,
        &trades,
        &ca_applied,
        &mut equity_carry_days,
        &OpeningAccount {
            cash: seg_cash0,
            lots: &initial_lots,
        },
    );
    let cash_final = pf.cash;
    let pf_fees = pf.total_fees;

    // ---------- 账户续跑快照（P3 地基，2026-10-19） ----------
    // 未给 `emit_account` 则不写任何文件（旧行为不受影响）。写的是**全精度** dump，
    // 供下一段 `--resume-from` 使用；给人看的 state 三件套仍是 round 过的另一套。
    // `as_of` = **本段最后一个已记账交易日**（= 权益横轴末行）—— 下一段据此跳过此前的
    // 除权事件、并把权益横轴起点接在它后面（不重不漏）。
    // 🔴 2026-10-21（X1）：修前取 `cash_log.last()`（= 最后一笔**成交**日）。两个后果：
    //    ① 段内末笔成交之后到段末之间若发生除权，下一段会**重放**它（重复计入权益）；
    //    ② 下一段权益横轴的起点落在成交日之后 ⇒ 与上一段**重叠**（X1 修复后会被管线
    //       的"重复权益日 fail-closed"抓住）。改取横轴末行后两条同时消失。
    // 🔴 必须回退到 `cfg.as_of`：**无成交的那一天也要有一个时点**，否则快照的 `as_of` 为空
    //    ⇒ 下一段 resume 时不跳过历史除权事件 ⇒ 持仓被重放放大、卖出后现金暴涨
    //    （2026-10-19 实测：逐日推进 31 天，期末现金变成 **11.4 亿**）。
    let account_as_of = days_seg
        .last()
        .cloned()
        .or_else(|| cash_log.last().map(|(d, _)| d.clone()))
        .or_else(|| trades.last().map(|t| t.date.clone()))
        .or_else(|| cfg.as_of.clone())
        .unwrap_or_default();
    let account_path = match &cfg.emit_account {
        None => None,
        Some(p) => {
            std::fs::write(p, pf.snapshot_full(&account_as_of).to_string())
                .map_err(|e| format!("error: 账户快照写入失败 {p}: {e}"))?;
            Some(p.clone())
        }
    };

    // ---------- 状态三件套（试跑输出，manage 契约 §2） ----------
    // `initial` = **段初持仓**：续跑段必须在 positions 起点就带上上一段的仓位，
    // 否则 `manage` 在第二段看不到那些票（2026-10-19 实测事故）。非续跑时为空 ⇒ 行为不变。
    let state = match &cfg.emit_state {
        Some(dir) => Some(crate::state::emit(
            &bars_mem,
            &trades,
            &equity,
            &ca_applied,
            dir,
            &initial_lots,
        )?),
        None => None,
    };

    Ok(Summary {
        trades,
        rejects,
        equity,
        cash_final,
        pf_fees,
        ca: ca_report,
        equity_carry_days,
        equity_days_extended,
        state,
        risk: risk.report(),
        account_path,
    })
}

/// 从 `account.json`（`Pf::snapshot_full` 的全精度 dump）重建账户 —— 续跑（P3 地基）。
///
/// **fail-closed**：文件读不到 / JSON 非法 / `schema != 1` / dump 里带历史成交 —— 一律报错。
/// 绝不静默退回"从零开始"：那会把"分段回测"悄悄变成"每段重置资金"，而结果看起来照常出。
fn resume_pf(
    path: &str,
    capital: f64,
    fees: Option<&serde_json::Value>,
) -> Result<(Pf, Option<String>), String> {
    let txt = std::fs::read_to_string(path)
        .map_err(|e| format!("bad_args: resume-from 读取失败 {path}: {e}"))?;
    let v: serde_json::Value = serde_json::from_str(&txt)
        .map_err(|e| format!("bad_args: resume-from 不是合法 JSON {path}: {e}"))?;
    let schema = v
        .get("schema")
        .and_then(serde_json::Value::as_i64)
        .unwrap_or(0);
    if schema != 1 {
        return Err(format!(
            "bad_args: resume-from 的 schema 须为 1，实际 {schema}（{path}）—— \
             续跑源必须是 `Pf::snapshot_full` 的产物（含 {{schema/portfolio 两键}}），\
             不能拿给人看的 `state/trades|positions|equity.parquet` 顶替（那套已 round，有舍入差）"
        ));
    }
    let trades_n = v
        .pointer("/portfolio/trades")
        .and_then(serde_json::Value::as_array)
        .map(|a| a.len())
        .unwrap_or(0);
    if trades_n > 0 {
        return Err(format!(
            "bad_args: resume-from 的账户快照带 {trades_n} 条历史成交 —— 续跑源应是 \
             `snapshot_full` 的产物（trades 恒空）；带旧成交会让本段报表重复计入历史。"
        ));
    }
    let mut pf = sim_core::portfolio::pf_of(&v, capital, fees)?;
    pf.trades.clear(); // 双保险（上面已拒非空 trades）
    // `as_of` = 该账户状态的时点。续跑侧据此**跳过 ex_date <= as_of 的除权事件** ——
    // 不跳会把持有期之前的历史送转/分红全部重放（2026-10-19 实测：100 股 → 8727 股）。
    // 缺 `as_of` 不算错（向后兼容），但会退化成"重放全部历史事件"，所以这里显式告警式注释。
    let as_of = v
        .get("as_of")
        .and_then(serde_json::Value::as_str)
        .map(|s| s.to_string());
    Ok((pf, as_of))
}

/// 推进除权除息游标：把 `ex_date <= upto` 的事件按 (ex_date, ts_code) 顺序应用到组合。
///
/// 无持仓的事件对组合零影响（`apply_to_pf` 返回 None）→ 不记账、不落快照；
/// 有现金变动的事件落一条**除权日**全精度现金快照（权益曲线按日取值 → 除权日当天即生效，
/// 且快照日期恒不早于前一条，`daily_equity` 的"取最后一条 <= 当日"语义不被破坏）。
fn drain_ca(
    table: &CaTable,
    idx: &mut usize,
    upto: &str,
    pf: &mut Pf,
    report: &mut CaReport,
    applied: &mut Vec<AppliedCa>,
    cash_log: &mut Vec<(String, f64)>,
) {
    while *idx < table.len() && table.ordered()[*idx].ex_date.as_str() <= upto {
        let ev = &table.ordered()[*idx];
        if let Some((out, rec)) = crate::ca::apply_to_pf(pf, ev) {
            report.note(&out);
            if out.cash_delta != 0.0 {
                cash_log.push((ev.ex_date.clone(), pf.cash)); // 全精度现金
            }
            applied.push(rec);
        }
        *idx += 1;
    }
}

/// 权益估算（`weight` 协议用）：现金 + 持仓 × **最后成交价**；无成交价的标的回退 `fallback`。
///
/// 口径说明：只用**已发生的成交价**做 mark ⇒ **无前视**；与风控 `RiskRt::equity` 同口径。
fn equity_est(
    pf: &Pf,
    held: &HashMap<String, i64>,
    last: &HashMap<String, f64>,
    fallback: f64,
) -> f64 {
    let mut eq = pf.cash;
    for (c, q) in held {
        if *q > 0 {
            let px = last
                .get(c)
                .copied()
                .filter(|x| x.is_finite() && *x > 0.0)
                .unwrap_or(fallback);
            eq += *q as f64 * px;
        }
    }
    eq
}

/// 撮合期持仓标的数（净 qty > 0 的标的；槽位机制用 —— 不用 Pf 内部账本，保持 sim_core 零改动）
fn held_count(held: &HashMap<String, i64>) -> usize {
    held.values().filter(|q| **q > 0).count()
}

// ---------------------------------------------------------------------------
// 风控运行时（P2，2026-10-19）
//
// 为什么在引擎内而不是 Python 管线：只有引擎在顺序撮合时持有**真实** cash/持仓/成交价；
// Python 管线手里的账户是"幻想试跑"产物（1e9 资金 + 1e-4 仓位），在那上面做急停等于用假账本风控。
//
// 三条不变量（改动时别破坏）：
//   ① `cfg = None` ⇒ 每个方法**立即 return**，不产生任何副作用（events/rejects 全空）——
//      这是"默认关 ⇒ 旧 run 逐位不变"的实现保证；
//   ② 只拦 `buy`，`sell` 一律放行（急停不停减仓；A 股 T+1 当日也卖不掉）；
//   ③ 估值只用**已知价**（最后一次成交价 / 成本价兜底），绝不拿成交 bar 的 close
//      —— NextOpen 模式下那根 bar 的 close 属于次日，用它会前视。
// ---------------------------------------------------------------------------
struct RiskRt {
    cfg: Option<RiskCfg>,
    cur_date: String,
    entries_today: usize,
    equity_peak: f64,
    equity_last: f64,
    halted_at: Option<String>,
    /// code -> 最后一次成交价（mark-to-last-fill）
    last_px: HashMap<String, f64>,
    rejects: usize,
    events: Vec<RiskEvent>,
}

impl RiskRt {
    fn new(cfg: Option<RiskCfg>) -> Self {
        RiskRt {
            cfg: cfg.filter(|c| !c.is_empty()), // 空配置 = 没开任何规则 ⇒ 走旧路径
            cur_date: String::new(),
            entries_today: 0,
            equity_peak: 0.0,
            equity_last: 0.0,
            halted_at: None,
            last_px: HashMap::new(),
            rejects: 0,
            events: Vec::new(),
        }
    }

    /// 权益估值：现金 + 持仓 × 最后成交价（无则回退成本价）
    fn equity(&self, pf: &Pf, held: &HashMap<String, i64>) -> f64 {
        let mut eq = pf.cash;
        for (code, q) in held {
            if *q > 0 {
                let px = self
                    .last_px
                    .get(code)
                    .copied()
                    .filter(|p| *p > 0.0)
                    .unwrap_or_else(|| pf.avg_cost(code));
                eq += *q as f64 * px;
            }
        }
        eq
    }

    /// 日切换：结算上一日权益 → 更新峰值 → 判组合急停 → 重置当日计数。
    /// **无前视**：此刻的所有 mark 都来自已发生的成交。
    fn on_date(&mut self, date: &str, pf: &Pf, held: &HashMap<String, i64>) {
        let Some(stop) = self.cfg.as_ref().and_then(|c| c.max_drawdown_stop_pct) else {
            // 没开急停也要维护峰值（报告里有用），但不算回撤
            self.update_peak(date, pf, held);
            return;
        };
        let eq = self.equity(pf, held);
        self.equity_last = eq;
        if self.cur_date.is_empty() || self.equity_peak <= 0.0 {
            self.equity_peak = eq.max(0.0);
        } else if eq > self.equity_peak {
            self.equity_peak = eq;
        }
        if self.halted_at.is_none() && self.equity_peak > 0.0 {
            let dd = eq / self.equity_peak - 1.0;
            if dd <= -stop {
                self.halted_at = Some(date.to_string());
                self.events.push(RiskEvent {
                    time: date.to_string(),
                    date: date.to_string(),
                    ts_code: String::new(),
                    rule: "halt",
                    detail: format!(
                        "组合回撤 {:.2}% 触发急停（阈值 {:.2}%；峰值 {:.2}；当前 {:.2}）",
                        dd * 100.0,
                        stop * 100.0,
                        self.equity_peak,
                        eq
                    ),
                });
            }
        }
        // 🔴 **同日短路**（2026-10-21 审查 **A2** 修复）。本函数在 `run()` 的
        //    **每笔成交 plan 循环**里被调用（`risk.on_date(&bar.date, …)`）⇒
        //    无条件清零会让 `entries_today` 在当天每笔成交后反复归零 ⇒
        //    `max_entries_per_day` 永远看到 0（**静默失效**）。单规则测试全绿，因为
        //    没有"急停 + 每日上限"的组合用例；而契约 §2.2 的示例配置正是这个组合。
        //    权益/峰值/急停判定仍按每笔成交更新（口径不变严也不放松），只有**日切记账**短路 ——
        //    与下一函数 `update_peak`（无急停时的同类逻辑）保持一致。
        if self.cur_date != date {
            self.cur_date = date.to_string();
            self.entries_today = 0;
        }
    }

    fn update_peak(&mut self, date: &str, pf: &Pf, held: &HashMap<String, i64>) {
        if self.cur_date == date {
            return;
        }
        let eq = self.equity(pf, held);
        self.equity_last = eq;
        if self.cur_date.is_empty() || eq > self.equity_peak {
            self.equity_peak = eq;
        }
        self.cur_date = date.to_string();
        self.entries_today = 0;
    }

    fn on_fill(&mut self, code: &str, price: f64) {
        if self.cfg.is_none() || !price.is_finite() || price <= 0.0 {
            return;
        }
        self.last_px.insert(code.to_string(), price);
    }

    /// 买入前风控检查：`Some(reason)` = 拒单（写进 rejects，可见）。
    fn check_buy(
        &mut self,
        d: &Decision,
        bar: &Bar,
        price: f64,
        add_qty: i64,
        pf: &Pf,
        held: &HashMap<String, i64>,
    ) -> Option<String> {
        // 先把配置值复制出来（Copy 类型）—— 否则 `&self.cfg` 的借用会与后面的 `&mut self` 冲突
        let c = self.cfg.as_ref()?;
        let (max_sym, max_tot, max_day) = (
            c.max_symbol_exposure_pct,
            c.max_total_exposure_pct,
            c.max_entries_per_day,
        );
        let deny = |rt: &mut RiskRt, rule: &'static str, reason: String| -> Option<String> {
            rt.rejects += 1;
            rt.events.push(RiskEvent {
                time: bar.time.clone(),
                date: bar.date.clone(),
                ts_code: d.ts_code.clone(),
                rule,
                detail: reason.clone(),
            });
            Some(reason)
        };

        // ① 组合急停（最高优先级：一旦触发，所有开仓都停）
        if let Some(at) = self.halted_at.clone() {
            return deny(self, "halt", format!("组合急停已触发（{at}），停止开仓"));
        }
        // ② 单日开仓笔数
        let day_limit_hit = max_day.is_some_and(|n| self.entries_today >= n);
        if day_limit_hit {
            return deny(
                self,
                "entries_per_day",
                format!("单日开仓笔数已达上限 {}", max_day.unwrap_or(0)),
            );
        }
        if !(price.is_finite() && price > 0.0) || add_qty <= 0 {
            return None; // 价格/数量非法交给下游原有校验（不在这里重复判）
        }
        let eq = self.equity(pf, held);
        if !(eq.is_finite() && eq > 0.0) {
            // 权益算不出来 ⇒ fail-closed：不许开仓（判不了就不能放行）
            return deny(
                self,
                "total_exposure",
                format!("权益不可用（{eq}），拒绝开仓"),
            );
        }
        // ③ 单票名义暴露
        if let Some(pct) = max_sym {
            let cur = held.get(&d.ts_code).copied().unwrap_or(0).max(0);
            let after = (cur + add_qty) as f64 * price;
            let ratio = after / eq;
            if ratio > pct + 1e-12 {
                return deny(
                    self,
                    "symbol_exposure",
                    format!(
                        "单票暴露 {:.2}% 超上限 {:.2}%（现有 {} 股 + 本次 {} 股 @ {:.4}，权益 {:.2}）",
                        ratio * 100.0,
                        pct * 100.0,
                        cur,
                        add_qty,
                        price,
                        eq
                    ),
                );
            }
        }
        // ④ 组合总暴露
        if let Some(pct) = max_tot {
            let mut expo = 0.0;
            for (code, q) in held {
                if *q > 0 {
                    let px = self
                        .last_px
                        .get(code)
                        .copied()
                        .filter(|p| *p > 0.0)
                        .unwrap_or_else(|| pf.avg_cost(code));
                    expo += *q as f64 * px;
                }
            }
            let after = expo + add_qty as f64 * price;
            let ratio = after / eq;
            if ratio > pct + 1e-12 {
                return deny(
                    self,
                    "total_exposure",
                    format!(
                        "组合暴露 {:.2}% 超上限 {:.2}%（现有 {:.2} + 本次 {:.2}，权益 {:.2}）",
                        ratio * 100.0,
                        pct * 100.0,
                        expo,
                        add_qty as f64 * price,
                        eq
                    ),
                );
            }
        }
        // 通过 ⇒ 计一次当日开仓
        self.entries_today += 1;
        None
    }

    fn report(self) -> RiskReport {
        let enabled = self.cfg.is_some();
        RiskReport {
            enabled,
            equity_basis: "mark_to_last_fill",
            rejects: self.rejects,
            halted_at: self.halted_at,
            events: self.events,
            equity_peak: self.equity_peak,
            equity_last: self.equity_last,
        }
    }
}

fn trade_from(d: &Decision, bar: &Bar, defers: u32, tr: &serde_json::Value) -> Trade {
    let get_f = |k: &str| tr.get(k).and_then(serde_json::Value::as_f64).unwrap_or(0.0);
    let get_i = |k: &str| tr.get(k).and_then(serde_json::Value::as_i64).unwrap_or(0);
    let side = tr
        .get("side")
        .and_then(serde_json::Value::as_str)
        .unwrap_or(&d.action)
        .to_string();
    Trade {
        // 挂单跨日时 `d.time` 已被推进到 `as_of`；成交回报仍用**原始**决策时间
        decision_time: d.orig_time.clone().unwrap_or_else(|| d.time.clone()),
        ts_code: d.ts_code.clone(),
        time: bar.time.clone(),
        date: bar.date.clone(),
        side,
        qty: get_i("qty"),
        price: get_f("price"),
        gross: get_f("gross"),
        fee: get_f("fee"),
        pnl: tr.get("pnl").and_then(serde_json::Value::as_f64),
        defers,
        note: String::new(),
    }
}

/// **段初账户**（P3 续跑 / P6 模拟盘的权益起点）：现金 + 段初批次持仓。
///
/// 为什么要有它：修前 `daily_equity` 的现金起点写死 `cfg.capital`、持仓只从本段
/// trades 累积 ⇒ 续跑段的曲线每段从初始资金起算、段初持仓不计市值（2026-10-21 审查 X1）。
pub struct OpeningAccount<'a> {
    /// 段初现金（= 续跑账户的 `pf.cash`；无续跑时 = `cfg.capital`）
    pub cash: f64,
    /// 段初批次持仓（`Pf::lots_dump()`：`(code, lot_date, qty, cost)`）
    pub lots: &'a [(String, String, f64, f64)],
}

/// 日级权益曲线（manage 契约 §2 的权益输入：日级 (date, 现金, 权益) 三元组）。
///
/// **现金用全精度快照（cash_log）**，不能用 trades 的 gross/fee 累计 —— 那些是
/// round 后的显示值，266 笔累计舍入会与 sim_train 的全精度 `pf.cash` 差几分
///（2026-09-24 黄金比对实测差 6 分）。除权除息的现金变动同样以快照入账（除权日当天生效）。
///
/// 持仓股数按日重放：**除权日先乘股数乘数、再应用当日成交**（与 `Pf` 批次同一乘数 →
/// 两条路径逐位同源，不各自重算）；无除权事件时乘数根本不参与乘法，逐位等于改造前。
fn daily_equity(
    store: &Store,
    days: &[String],
    cash_log: &[(String, f64)],
    trades: &[Trade],
    applied: &[AppliedCa],
    carry_days: &mut usize,
    open: &OpeningAccount<'_>,
) -> Vec<(String, f64, f64)> {
    if days.is_empty() {
        return Vec::new();
    }
    // 🔴 现金起点 = **段初账户现金**（`cash0`），不是 `cfg.capital`（2026-10-21 审查 X1 修复）。
    //    修前写死 `cfg.capital` ⇒ 续跑段（P3 段间编排 / 模拟盘）的曲线每段都从初始资金起算、
    //    段初持仓也不计市值。现存产物实测：三段各 790 行、全从 1,000,000 起步，
    //    按 pipeline 口径合并后总收益 −70.17%（真实口径应≈一次跑），且**没有任何告警**。
    let mut cash = open.cash;
    // 股数用 f64：送转后不再必然整数（比例带 float32 噪声时会出现小数股）。
    // 无事件时值恒为整数的精确表示，与原 i64 路径逐位一致（整数和 < 2^53 无舍入）。
    let mut net: HashMap<&str, f64> = HashMap::new();
    // 段初持仓（续跑时非空）：先入账，后面的成交在它上面加减 —— 与 `Pf` 批次账本同源
    //（`lots_dump()` 逐批次 dump，这里按标的求和成净持仓，与 trades 的净额口径一致）。
    for (code, _lot_date, qty, _cost) in open.lots {
        if *qty != 0.0 {
            *net.entry(code.as_str()).or_insert(0.0) += *qty;
        }
    }
    let (mut ci, mut ti, mut ai) = (0usize, 0usize, 0usize);
    let mut out = Vec::with_capacity(days.len());
    for day in days {
        while ci < cash_log.len() && cash_log[ci].0.as_str() <= day.as_str() {
            cash = cash_log[ci].1;
            ci += 1;
        }
        // 除权日：先调整已有持仓股数（成本不影响权益 mark，只在卖出时进盈亏）
        while ai < applied.len() && applied[ai].ex_date.as_str() <= day.as_str() {
            let a = &applied[ai];
            if let Some(q) = net.get_mut(a.ts_code.as_str()) {
                *q *= a.qty_scale;
            }
            ai += 1;
        }
        while ti < trades.len() && trades[ti].date.as_str() <= day.as_str() {
            let t = &trades[ti];
            let q = net.entry(t.ts_code.as_str()).or_insert(0.0);
            *q += if t.side == "buy" {
                t.qty as f64
            } else {
                -(t.qty as f64)
            };
            ti += 1;
        }
        let mut pos = 0.0;
        for (code, q) in &net {
            // 持仓市值 = **原始价**日收盘 × 股数（绝对量；day_close 有 raw_close 时即原始价），
            // 与成交价同口径 —— 权益/绩效因此是真实资金口径，而非复权价口径。
            // 2026-10-01（全项目 review 修复）：当日无 bar（停牌/缺口）时按**最后可得收盘**
            // 沿用（mark-to-last），而不是整只不计入 —— 后者会让当天权益只剩现金，
            // 实测单只缺一根即造出 max_drawdown=0.95 / annualized=1478 的假暴跌。
            if *q != 0.0
                && let Some((close, carried)) = store.day_close_carry(code, day)
            {
                pos += *q * close;
                if carried {
                    *carry_days += 1;
                }
            }
        }
        out.push((day.clone(), cash, cash + pos));
    }
    out
}

// ---------------------------------------------------------------------------
// 阶段 3 验收测试：手工算例逐笔一致（方案 §7 验收①）
// 期望值用独立公式推导（不复用被测逻辑），逐笔断言价格/费用/盈亏/T+1/顺延。
// ---------------------------------------------------------------------------
#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU32, Ordering};

    static SEQ: AtomicU32 = AtomicU32::new(0);

    /// 写临时 parquet fixture（行数组 → 每行自动加括号成 VALUES 行），返回 (bars, decisions, dir)
    fn fixture(bars_rows: &[&str], dec_rows: &[&str]) -> (String, String, String) {
        let n = SEQ.fetch_add(1, Ordering::SeqCst);
        // 每个测试独立目录（并发跑时 remove_dir_all 不会删掉别人的 fixture）
        let dir = std::env::temp_dir().join(format!("strategy_rs_t{}_{}", std::process::id(), n));
        std::fs::create_dir_all(&dir).unwrap();
        let rows = |rs: &[&str]| -> String {
            rs.iter()
                .map(|r| format!("({r})"))
                .collect::<Vec<_>>()
                .join(",")
        };
        let bars = dir
            .join(format!("b{n}.parquet"))
            .to_string_lossy()
            .to_string();
        let dec = dir
            .join(format!("d{n}.parquet"))
            .to_string_lossy()
            .to_string();
        let con = duckdb::Connection::open(":memory:").unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v\
                 (ts_code, time, open, high, low, close, vol, amount)) \
                 TO '{}' (FORMAT PARQUET)",
                rows(bars_rows),
                bars.replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v(ts_code, time, action)) \
                 TO '{}' (FORMAT PARQUET)",
                rows(dec_rows),
                dec.replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        (bars, dec, dir.to_string_lossy().to_string())
    }

    const F: Cfg = Cfg {
        capital: 1_000_000.0,
        size_fraction: 0.95,
        defer_max: 3,
        limit_tol: 0.002,
        fill_mode: FillMode::NextOpen,
        sell_fill: None,
        max_positions: 0,
        emit_state: None,
        // 旧行为基线：**不启用**事件表（除权除息用例各自显式打开）
        xdxr: None,
        // 旧行为基线：**不覆盖费率**（走 sim_core::portfolio::defaults）——
        // 加成本开关时的硬约束「不传 = 逐位不变」正是靠这个 None 表达
        fees: None,
        // 旧行为基线：**不启用风控**（P2 硬约束「不传 --risk-config ⇒ 逐位不变」靠这个 None 表达）
        risk: None,
        // 旧行为基线：**不从账户续跑、不写账户快照**（P3 地基，同上：不传即逐位不变）
        resume_from: None,
        emit_account: None,
        // 旧行为基线：**不截断行情、无挂单**（P6，同上：不传即逐位不变）
        as_of: None,
        pending_in: None,
        pending_out: None,
    };

    // ------------------------------------------------------------------
    // P2 风控（2026-10-19）：四条规则 + 默认关 + 配置 fail-closed
    // ------------------------------------------------------------------

    /// 默认关：未传配置时 `risk.enabled=false`、账全零、交易结果不变。
    #[test]
    fn risk_disabled_keeps_run_identical() {
        let bars = [
            "'000001.SZ','2024-01-02',10.0,10.6,9.9,10.5,1000.0,10000.0",
            "'000001.SZ','2024-01-03',10.0,10.6,9.9,10.5,1000.0,10000.0",
        ];
        let dec = ["'000001.SZ','2024-01-02','buy',1000"];
        let (b, d, dir) = fixture_qty(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, None, &F).expect("run");
        assert_eq!(s.trades.len(), 1, "{:?}", s.rejects);
        assert!(!s.risk.enabled, "未传配置时 risk.enabled 必须为 false");
        assert_eq!(s.risk.rejects, 0);
        assert!(s.risk.events.is_empty());
        assert!(s.risk.halted_at.is_none());
        assert_eq!(s.risk.equity_basis, "mark_to_last_fill");
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 单日开仓笔数上限：同日第二笔开仓被拒（进 rejects，可见，不静默）。
    #[test]
    fn risk_max_entries_per_day_blocks_second() {
        let bars = [
            "'000001.SZ','2024-01-02',10.0,10.6,9.9,10.5,1000.0,10000.0",
            "'000001.SZ','2024-01-03',10.0,10.6,9.9,10.5,1000.0,10000.0",
            "'000002.SZ','2024-01-02',10.0,10.6,9.9,10.5,1000.0,10000.0",
            "'000002.SZ','2024-01-03',10.0,10.6,9.9,10.5,1000.0,10000.0",
        ];
        let dec = [
            "'000001.SZ','2024-01-02','buy',1000",
            "'000002.SZ','2024-01-02','buy',1000",
        ];
        let (b, d, dir) = fixture_qty(&bars, &dec);
        let cfg = Cfg {
            risk: Some(RiskCfg {
                max_entries_per_day: Some(1),
                ..Default::default()
            }),
            ..F
        };
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, None, &cfg).expect("run");
        assert_eq!(s.trades.len(), 1, "只许一笔开仓：{:?}", s.rejects);
        assert_eq!(s.rejects.len(), 1);
        assert!(
            s.rejects[0].reason.contains("单日开仓笔数已达上限"),
            "{}",
            s.rejects[0].reason
        );
        assert_eq!(s.risk.rejects, 1);
        assert_eq!(s.risk.events.len(), 1);
        assert_eq!(s.risk.events[0].rule, "entries_per_day");
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 单票暴露上限：一次买入顶过阈值 ⇒ 拒；上限放到 100% ⇒ 同一笔放行（**正反例同测**）。
    #[test]
    fn risk_symbol_exposure_blocks_and_allows() {
        let bars = [
            "'000001.SZ','2024-01-02',10.0,10.6,9.9,10.0,1000.0,10000.0",
            "'000001.SZ','2024-01-03',10.0,10.6,9.9,10.0,1000.0,10000.0",
        ];
        // 95,000 股 @10 = 95 万 ≈ 期初权益 100 万的 95%
        let dec = ["'000001.SZ','2024-01-02','buy',95000"];
        let (b, d, dir) = fixture_qty(&bars, &dec);

        let tight = Cfg {
            risk: Some(RiskCfg {
                max_symbol_exposure_pct: Some(0.5),
                ..Default::default()
            }),
            ..F
        };
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, None, &tight).expect("run");
        assert_eq!(s.trades.len(), 0);
        assert_eq!(s.rejects.len(), 1);
        assert!(
            s.rejects[0].reason.contains("单票暴露"),
            "{}",
            s.rejects[0].reason
        );

        let loose = Cfg {
            risk: Some(RiskCfg {
                max_symbol_exposure_pct: Some(1.0),
                ..Default::default()
            }),
            ..F
        };
        let store2 = Store::open_ex(&b, &d, None).expect("open");
        let s2 = run(&store2, None, &loose).expect("run");
        assert_eq!(s2.trades.len(), 1, "上限 100% 时应放行：{:?}", s2.rejects);
        assert_eq!(s2.risk.rejects, 0);
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 组合回撤急停：腰斩卖出后权益跌破阈值 ⇒ 后续开仓被拒（**只停买，不停卖**）。
    #[test]
    fn risk_halt_stops_entries_after_drawdown() {
        let bars = [
            "'000001.SZ','2024-01-02',10.0,10.6,9.9,10.0,1000.0,10000.0",
            "'000001.SZ','2024-01-03',10.0,10.6,9.9,10.0,1000.0,10000.0",
            "'000001.SZ','2024-01-04',5.0,5.2,4.9,5.0,1000.0,10000.0",
            "'000001.SZ','2024-01-05',5.0,5.2,4.9,5.0,1000.0,10000.0",
            "'000002.SZ','2024-01-06',10.0,10.6,9.9,10.0,1000.0,10000.0",
            "'000002.SZ','2024-01-07',10.0,10.6,9.9,10.0,1000.0,10000.0",
        ];
        let dec = [
            "'000001.SZ','2024-01-02','buy',50000", // 01-03 成交 @10 → 50 万
            "'000001.SZ','2024-01-04','sell',50000", // 01-05 成交 @5 → 现金 75 万（权益 −25%）
            "'000002.SZ','2024-01-06','buy',1000",  // 01-07 成交前应被急停拦下
        ];
        let (b, d, dir) = fixture_qty(&bars, &dec);
        let cfg = Cfg {
            risk: Some(RiskCfg {
                max_drawdown_stop_pct: Some(0.05),
                ..Default::default()
            }),
            ..F
        };
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, None, &cfg).expect("run");
        assert_eq!(s.trades.len(), 2, "买+卖应都成交：{:?}", s.rejects);
        assert_eq!(s.rejects.len(), 1, "{:?}", s.rejects);
        assert!(
            s.rejects[0].reason.contains("组合急停"),
            "{}",
            s.rejects[0].reason
        );
        assert_eq!(s.risk.halted_at.as_deref(), Some("2024-01-07"));
        assert_eq!(s.risk.events.len(), 2, "一条 halt + 一条被拦的开仓");
        assert_eq!(s.risk.events[0].rule, "halt");
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 配置解析 fail-closed：空对象 / 拼错键 / 越界 / 非 JSON 一律报错（不静默失效）。
    #[test]
    fn risk_config_parse_fails_closed() {
        assert!(parse_risk_cfg("").expect("空串").is_none(), "空串 = 不启用");
        assert!(parse_risk_cfg("   ").expect("空白").is_none());
        assert!(
            parse_risk_cfg("{}").is_err(),
            "空对象必须报错：传了配置却没生效属静默失效"
        );
        assert!(
            parse_risk_cfg(r#"{"max_drawdown_stop_pct":0.1}"#)
                .expect("正常配置")
                .is_some()
        );
        assert!(
            parse_risk_cfg(r#"{"max_drawdown_stop_pct":1.5}"#).is_err(),
            "越界"
        );
        assert!(
            parse_risk_cfg(r#"{"max_drawdown_stop_pct":0}"#).is_err(),
            "0 非有效阈值"
        );
        assert!(
            parse_risk_cfg(r#"{"max_drawdon_stop_pct":0.1}"#).is_err(),
            "拼错键必须报错"
        );
        assert!(parse_risk_cfg("not json").is_err());
        assert!(RiskCfg::default().is_empty(), "空配置判定");
        assert!(
            !RiskCfg {
                max_entries_per_day: Some(3),
                ..Default::default()
            }
            .is_empty()
        );
    }

    // ------------------------------------------------------------------
    // P3 地基：账户续跑（2026-10-19）
    // ------------------------------------------------------------------

    /// **黄金判据**：分两段跑（第二段 `--resume-from` 第一段的账户）必须与**一次跑完**
    /// 在成交笔数 / 期末现金 / 累计费用 / 卖出盈亏上**逐位一致**。
    ///
    /// 这是"分段闭环"能不能成立的地基：`pipeline` 打算把长区间切成数段、段间用真实账户推进，
    /// 让策略在每段都看到真账户。续跑本身若有精度损失，后面所有编排都是错的。
    #[test]
    fn resume_from_account_matches_single_run() {
        let bars = [
            "'600000.SH','2024-01-02',10.0,10.6,9.9,10.0,1000.0,10000.0",
            "'600000.SH','2024-01-03',10.0,10.6,9.9,10.2,1000.0,10000.0",
            "'600000.SH','2024-01-04',10.2,10.8,10.0,10.5,1000.0,10000.0",
            "'600000.SH','2024-01-05',10.5,11.0,10.3,10.8,1000.0,10000.0",
        ];
        // 一次跑完：买（01-03 成交）+ 卖（01-05 成交）
        let (b_all, d_all, dir_all) = fixture_qty(
            &bars,
            &[
                "'600000.SH','2024-01-02','buy',1000",
                "'600000.SH','2024-01-04','sell',1000",
            ],
        );
        let s_all = run(
            &Store::open_ex(&b_all, &d_all, None).expect("open"),
            None,
            &F,
        )
        .expect("run all");
        assert_eq!(s_all.trades.len(), 2, "{:?}", s_all.rejects);

        // 第一段：只买，跑完把账户 dump 出来
        let (b1, d1, dir1) = fixture_qty(&bars, &["'600000.SH','2024-01-02','buy',1000"]);
        let acc = format!("{dir1}/account.json");
        let cfg_a = Cfg {
            emit_account: Some(acc.clone()),
            ..F
        };
        let s_a = run(&Store::open_ex(&b1, &d1, None).expect("open"), None, &cfg_a).expect("run A");
        assert_eq!(s_a.trades.len(), 1);
        assert_eq!(s_a.account_path.as_deref(), Some(acc.as_str()));

        // 第二段：从第一段账户续跑，只卖
        let (b2, d2, _dir2) = fixture_qty(&bars, &["'600000.SH','2024-01-04','sell',1000"]);
        let cfg_b = Cfg {
            resume_from: Some(acc.clone()),
            ..F
        };
        let s_b = run(&Store::open_ex(&b2, &d2, None).expect("open"), None, &cfg_b).expect("run B");
        assert_eq!(s_b.trades.len(), 1, "{:?}", s_b.rejects);

        // 逐位一致：现金 / 费用 / 卖出成交价与盈亏
        assert_eq!(
            s_b.cash_final.to_bits(),
            s_all.cash_final.to_bits(),
            "期末现金必须逐位一致（分段不得引入精度或口径差）"
        );
        assert_eq!(
            s_b.pf_fees.to_bits(),
            s_all.pf_fees.to_bits(),
            "累计费用一致"
        );
        assert_eq!(
            s_b.trades[0].price.to_bits(),
            s_all.trades[1].price.to_bits(),
            "卖出成交价一致"
        );
        assert_eq!(
            s_b.trades[0].pnl.map(f64::to_bits),
            s_all.trades[1].pnl.map(f64::to_bits),
            "卖出盈亏一致（成本基数跨段保住了）"
        );
        let _ = std::fs::remove_dir_all(&dir_all);
        let _ = std::fs::remove_dir_all(&dir1);
    }

    /// 2026-10-21 审查 **X1（P0）**：续跑段的**权益曲线**必须从**段初账户**起算，
    /// 且权益横轴只覆盖本段 —— 两条都要能变红。
    ///
    /// 修前形态（现存产物实测 `工作区\策略层架构调整_20261019\_p3_loop_seg`）：
    /// 每段 790 行、全从 1,000,000 起步、段初持仓完全不计市值 ⇒ 合并曲线 = 最后一段，
    /// 复算总收益 −70.17% / MDD −80.94%，而 **rc=0、无任何告警**。
    #[test]
    fn resume_segment_equity_starts_from_segment_account() {
        let bars = [
            "'600000.SH','2024-01-02',10.0,10.6,9.9,10.0,1000.0,10000.0",
            "'600000.SH','2024-01-03',10.0,10.6,9.9,10.2,1000.0,10000.0",
            "'600000.SH','2024-01-04',10.2,10.8,10.0,10.5,1000.0,10000.0",
            "'600000.SH','2024-01-05',10.5,11.0,10.3,10.8,1000.0,10000.0",
        ];
        // 段0：01-02 决策买 1000 股（01-03 开盘成交），截断到 01-03，账户 dump 出来
        let (b0, d0, dir0) = fixture_qty(&bars, &["'600000.SH','2024-01-02','buy',1000"]);
        let acc = format!("{dir0}/acc_seg0.json");
        let cfg0 = Cfg {
            as_of: Some("2024-01-03".into()),
            emit_account: Some(acc.clone()),
            ..F
        };
        let s0 = run(&Store::open_ex(&b0, &d0, None).expect("open"), None, &cfg0).expect("seg0");
        assert_eq!(s0.trades.len(), 1, "{:?}", s0.rejects);
        // 判据⓪（P6 未来日期泄漏）：`--as-of` 必须同时截断权益横轴
        assert_eq!(
            s0.equity.last().expect("段0 有权益").0,
            "2024-01-03",
            "权益横轴末行必须 = --as-of（修前会排到 bars 末日 01-05）"
        );

        // 段1：只给一条**落在段1窗口内**的卖决策（01-04 决策 → 01-05 开盘成交），
        //      从段0账户续跑 ⇒ 第一行（01-04）应 = 段初现金 + 段初持仓×当日收盘
        let (b1, d1, dir1) = fixture_qty(&bars, &["'600000.SH','2024-01-04','sell',1000"]);
        let cfg1 = Cfg {
            resume_from: Some(acc.clone()),
            as_of: Some("2024-01-05".into()),
            ..F
        };
        let s1 = run(&Store::open_ex(&b1, &d1, None).expect("open"), None, &cfg1).expect("seg1");

        // 判据①（横轴只覆盖本段）：修前从 2024-01-02 起（整窗重放）
        assert_eq!(
            s1.equity.first().expect("段1 有权益").0,
            "2024-01-04",
            "续跑段权益横轴必须只覆盖本段（> resume_as_of）"
        );
        // 判据②（段初持仓计市值）：cash0 + 1000 股 × 01-04 收盘 10.5
        let want = s0.cash_final + 1000.0 * 10.5;
        let got = s1.equity.first().unwrap().2;
        assert!(
            (got - want).abs() < 0.01,
            "段初权益 = 段初现金({}) + 段初持仓 1000×10.5 = {want}，实际 {got}",
            s0.cash_final
        );
        // 判据③（关键负例）：修前这里恒等于 cfg.capital（段初持仓完全不计）
        assert!(
            (got - F.capital).abs() > 1.0,
            "段初权益不得等于初始资金（修前形态）：got={got} capital={}",
            F.capital
        );
        // 判据④：段1 收盘仍是"段初现金 + 卖出现金"（无隐藏重复计入）
        assert_eq!(s1.trades.len(), 1, "{:?}", s1.rejects);
        assert!(
            (s1.equity.last().unwrap().2 - s1.cash_final).abs() < 0.01,
            "卖光后末行权益应 = 现金"
        );
        let _ = std::fs::remove_dir_all(&dir0);
        let _ = std::fs::remove_dir_all(&dir1);
    }

    /// 2026-10-21 审查 **A2**：`max_entries_per_day` 不得被**同日多笔成交**清零。
    ///
    /// 修前：`on_date()` 尾部无条件 `entries_today = 0`，而它在**每笔成交 plan** 的循环里
    /// 被调用 ⇒ 同日第 2 笔成交时计数已归零 ⇒ 上限永远看到 0（静默失效，rc=0、无告警）。
    /// ⚠️ 必须**同时**给 `max_drawdown_stop_pct`（否则 `on_date` 走 `update_peak` 那条
    /// 早就有短路的分支，测不出这个 bug）—— 契约 §2.2 的示例配置正是这个组合。
    #[test]
    fn max_entries_per_day_survives_same_day_fills() {
        let bars = [
            "'600000.SH','2024-01-02',10.0,10.1,9.9,10.0,1000.0,10000.0",
            "'600000.SH','2024-01-03',10.0,10.1,9.9,10.0,1000.0,10000.0",
            "'600001.SH','2024-01-02',10.0,10.1,9.9,10.0,1000.0,10000.0",
            "'600001.SH','2024-01-03',10.0,10.1,9.9,10.0,1000.0,10000.0",
            "'600002.SH','2024-01-02',10.0,10.1,9.9,10.0,1000.0,10000.0",
            "'600002.SH','2024-01-03',10.0,10.1,9.9,10.0,1000.0,10000.0",
        ];
        // 同日三笔买入（都按 next_open 在 01-03 成交）
        let dec = [
            "'600000.SH','2024-01-02','buy',100",
            "'600001.SH','2024-01-02','buy',100",
            "'600002.SH','2024-01-02','buy',100",
        ];
        let (b, d, dir) = fixture_qty(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let cfg = Cfg {
            // 急停阈值给足（不触发），但**必须给** —— 否则走 update_peak 分支测不到 A2
            risk: Some(RiskCfg {
                max_drawdown_stop_pct: Some(0.9),
                max_entries_per_day: Some(2),
                ..Default::default()
            }),
            ..F
        };
        let s = run(&store, None, &cfg).expect("run");
        assert_eq!(
            s.trades.len(),
            2,
            "单日上限 2 ⇒ 只许 2 笔成交（修前 3 笔全成交）：{:?}",
            s.trades.iter().map(|t| &t.ts_code).collect::<Vec<_>>()
        );
        let hit: Vec<&str> = s
            .rejects
            .iter()
            .filter(|r| r.reason.contains("单日开仓笔数已达上限"))
            .map(|r| r.ts_code.as_str())
            .collect();
        assert_eq!(
            hit.len(),
            1,
            "第 3 笔必须落 rejects 且原因指名每日上限：{:?}",
            s.rejects
        );
        assert!(s.risk.enabled, "风控可观测账应记录 enabled=true");
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 2026-10-21 审查 **A3**：**不在决策文件里的标的**（挂单 / 段初持仓）必须有 day_close。
    ///
    /// 修前 `codes`/`day_close` 只按决策文件建 ⇒ 这些标的
    /// ① 权益漏市值 ② 涨跌停判定跳过（prev_close=None）③ 除权事件被 filter_codes 丢掉。
    /// 本用例把 ① 做成能变红的判据（②③ 需要 xdxr + 涨跌停样本，见交付报告的"未验证"）。
    #[test]
    fn pending_and_resumed_codes_get_day_close() {
        // ---------- ① 挂单标的（--pending-in）不在决策文件里 ----------
        let bars = [
            "'600000.SH','2024-01-02',10.0,10.1,9.9,10.0,1000.0,10000.0",
            "'600000.SH','2024-01-03',10.0,10.1,9.9,10.0,1000.0,10000.0",
            "'600000.SH','2024-01-04',10.0,10.1,9.9,10.0,1000.0,10000.0",
            "'600009.SH','2024-01-02',50.0,50.1,49.9,50.0,1000.0,50000.0",
            "'600009.SH','2024-01-03',50.0,50.1,49.9,50.0,1000.0,50000.0",
            "'600009.SH','2024-01-04',50.0,50.1,49.9,50.0,1000.0,50000.0",
        ];
        let (b, d, dir) = fixture_qty(&bars, &["'600000.SH','2024-01-02','buy',100"]);
        let pend = format!("{dir}/pending.json");
        std::fs::write(
            &pend,
            r#"[{"ts_code":"600009.SH","time":"2024-01-02","action":"buy","qty":1000.0,"attempts":0}]"#,
        )
        .unwrap();
        let codes = vec!["600009.SH".to_string()]; // = main.rs peek 出来的结果
        let store = Store::open_ex_codes(&b, &d, None, &codes).expect("open");
        let cfg = Cfg {
            pending_in: Some(pend),
            ..F
        };
        let s = run(&store, None, &cfg).expect("run");
        assert_eq!(s.trades.len(), 2, "两笔都应成交：{:?}", s.rejects);
        let eq = |day: &str| {
            s.equity
                .iter()
                .find(|(x, _, _)| x == day)
                .unwrap_or_else(|| panic!("权益缺 {day}"))
                .2
        };
        // 权益 − 现金 = 持仓市值。两标的价格全程不变、都不除权 ⇒ 市值恒为
        // 100×10 + 1000×50 = 51,000；修前 600009.SH 没有 day_close ⇒ 只有 1,000。
        let mv = eq("2024-01-04") - s.cash_final;
        assert!(
            mv > 45_000.0,
            "挂单标的持仓必须计市值（修前漏 ⇒ 只有 1,000）：市值={mv}"
        );
        let _ = std::fs::remove_dir_all(&dir);

        // ---------- ② 段初持仓标的（--resume-from）不在本段决策文件里 ----------
        let (b1, d1, dir1) = fixture_qty(&bars, &["'600009.SH','2024-01-02','buy',1000"]);
        let acc = format!("{dir1}/acc.json");
        // 段0 只跑到 01-03（`--as-of`）⇒ 账户快照的 as_of = 01-03 ⇒ 下一段横轴 = [01-04]
        let cfg1 = Cfg {
            as_of: Some("2024-01-03".into()),
            emit_account: Some(acc.clone()),
            ..F
        };
        let s1 = run(&Store::open_ex(&b1, &d1, None).expect("open"), None, &cfg1).expect("seg0");
        assert_eq!(s1.trades.len(), 1);

        // 本段决策只提 600000.SH（01-03 决策 → 01-04 开盘成交）；
        // 持仓的 600009.SH **完全不在决策文件里** —— 这正是 A3 的形态
        let (b2, d2, dir2) = fixture_qty(&bars, &["'600000.SH','2024-01-03','buy',100"]);
        let store2 =
            Store::open_ex_codes(&b2, &d2, None, &["600009.SH".to_string()]).expect("open2");
        let cfg2 = Cfg {
            resume_from: Some(acc),
            as_of: Some("2024-01-04".into()),
            ..F
        };
        let s2 = run(&store2, None, &cfg2).expect("seg1");
        let last = s2.equity.last().expect("段1 有权益");

        // 段初持仓 1000×50 必须出现在权益里（修前 day_close 缺该码 ⇒ 漏 5 万）
        let mv2 = last.2 - s2.cash_final;
        assert!(
            mv2 > 45_000.0,
            "段初持仓标的必须计市值（修前只有新仓的 1,000）：市值={mv2}"
        );
        let _ = std::fs::remove_dir_all(&dir1);
        let _ = std::fs::remove_dir_all(&dir2);
    }

    /// 续跑源 fail-closed：文件缺失 / schema 不符 / 带历史成交 —— 一律报错，
    /// **绝不静默退回"从零开始"**（那会让分段回测悄悄变成每段重置资金）。
    #[test]
    fn resume_from_bad_source_is_rejected() {
        let bars = ["'600000.SH','2024-01-02',10.0,10.6,9.9,10.0,1000.0,10000.0"];
        let (b, d, dir) = fixture_qty(&bars, &["'600000.SH','2024-01-02','buy',1000"]);
        // ① 文件不存在
        let cfg = Cfg {
            resume_from: Some(format!("{dir}/nope.json")),
            ..F
        };
        let e = run(&Store::open_ex(&b, &d, None).expect("open"), None, &cfg).unwrap_err();
        assert!(e.contains("resume-from 读取失败"), "{e}");
        // ② schema 不对（拿别的 JSON 顶替）
        let bad = format!("{dir}/bad.json");
        std::fs::write(&bad, r#"{"portfolio":{"cash":1.0}}"#).unwrap();
        let cfg = Cfg {
            resume_from: Some(bad),
            ..F
        };
        let e = run(&Store::open_ex(&b, &d, None).expect("open"), None, &cfg).unwrap_err();
        assert!(e.contains("schema 须为 1"), "{e}");
        // ③ 带历史成交（不是 snapshot_full 的产物）
        let with_trades = format!("{dir}/wt.json");
        std::fs::write(
            &with_trades,
            r#"{"schema":1,"portfolio":{"cash":1.0,"positions":{},"trades":[{"a":1}]}}"#,
        )
        .unwrap();
        let cfg = Cfg {
            resume_from: Some(with_trades),
            ..F
        };
        let e = run(&Store::open_ex(&b, &d, None).expect("open"), None, &cfg).unwrap_err();
        assert!(e.contains("历史成交"), "{e}");
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 续跑源的 `state` 三件套必须**在起点就带着段初持仓**（2026-10-19 事故回归）：
    /// 否则 `manage` 在第二段看不到上一段买的票 —— 它会当成"空仓"重新规划，
    /// 而出场决策又按"没有这些票"发，最终表现为孤儿仓位。
    #[test]
    fn resume_state_includes_initial_positions() {
        let bars = [
            "'600000.SH','2024-01-02',10.0,10.6,9.9,10.0,1000.0,10000.0",
            "'600000.SH','2024-01-03',10.0,10.6,9.9,10.2,1000.0,10000.0",
            "'600000.SH','2024-01-04',10.2,10.8,10.0,10.5,1000.0,10000.0",
        ];
        // 段1：买入 1000 股，dump 账户 + state
        let (b1, d1, dir1) = fixture_qty(&bars, &["'600000.SH','2024-01-02','buy',1000"]);
        let acc = format!("{dir1}/account.json");
        let st1 = format!("{dir1}/state1");
        let cfg_a = Cfg {
            emit_account: Some(acc.clone()),
            emit_state: Some(st1),
            ..F
        };
        let s_a = run(&Store::open_ex(&b1, &d1, None).expect("open"), None, &cfg_a).expect("run A");
        assert_eq!(s_a.trades.len(), 1);

        // 段2：从段1账户续跑（本段**无成交**），state 里必须仍有 1000 股
        let (b2, d2, dir2) = fixture_qty(&bars, &["'600000.SH','2024-01-03','buy',1000"]);
        // 用一个"只在未来成交"的决策让本段产生 0 笔成交：决策时点晚于最后一根 bar
        let st2 = format!("{dir2}/state2");
        let cfg_b = Cfg {
            resume_from: Some(acc),
            emit_state: Some(st2.clone()),
            ..F
        };
        let (b3, d3, dir3) = fixture_qty(&bars, &["'600000.SH','2024-12-31','buy',1000"]);
        let s_b = run(&Store::open_ex(&b3, &d3, None).expect("open"), None, &cfg_b).expect("run B");
        assert_eq!(s_b.trades.len(), 0, "本段不应有成交：{:?}", s_b.rejects);

        let con = duckdb::Connection::open_in_memory().unwrap();
        let pos_path = format!("{st2}/positions.parquet");
        let n: i64 = con
            .query_row(
                &format!(
                    "SELECT count(*) FROM read_parquet('{}') WHERE ts_code = '600000.SH' AND qty = 1000",
                    pos_path.replace('\'', "''")
                ),
                [],
                |r| r.get(0),
            )
            .expect("读 positions 失败");
        assert!(
            n > 0,
            "续跑段的 positions 必须包含段初持仓（否则 manage 看不到上一段买的票）"
        );
        let _ = std::fs::remove_dir_all(&dir1);
        let _ = std::fs::remove_dir_all(&dir2);
        let _ = std::fs::remove_dir_all(&dir3);
        let _ = (b2, d2);
    }

    /// 端到端场景的回归：**缺省 sizing 买入 + 缺省全卖**跨续跑边界时必须等价。    ///
    /// 这条是 `_P3_续跑端到端.py` 在真实数据上撞到异常后补的（2026-10-19）：
    /// 决策不带 `qty/frac` 时买入走 `size_fraction`、卖出走"全部可卖"，
    /// 而"全部可卖"依赖 `pf` 的批次日期 —— 续跑后批次日期是否还在，必须被钉住。
    #[test]
    fn resume_with_default_sizing_and_default_sell() {
        let bars = [
            "'600000.SH','2024-01-02',10.0,10.6,9.9,10.0,1000.0,10000.0",
            "'600000.SH','2024-01-03',10.0,10.6,9.9,10.2,1000.0,10000.0",
            "'600000.SH','2024-01-04',10.2,10.8,10.0,10.5,1000.0,10000.0",
            "'600000.SH','2024-01-05',10.5,11.0,10.3,10.8,1000.0,10000.0",
        ];
        // 一次跑：缺省买入（无 qty 列）+ 缺省全卖
        let (b_all, d_all, dir_all) = fixture(
            &bars,
            &[
                "'600000.SH','2024-01-02','buy'",
                "'600000.SH','2024-01-04','sell'",
            ],
        );
        let s_all = run(
            &Store::open_ex(&b_all, &d_all, None).expect("open"),
            None,
            &F,
        )
        .expect("run all");
        assert_eq!(s_all.trades.len(), 2, "{:?}", s_all.rejects);

        // 段1：只买，dump 账户
        let (b1, d1, dir1) = fixture(&bars, &["'600000.SH','2024-01-02','buy'"]);
        let acc = format!("{dir1}/account.json");
        let cfg_a = Cfg {
            emit_account: Some(acc.clone()),
            ..F
        };
        let s_a = run(&Store::open_ex(&b1, &d1, None).expect("open"), None, &cfg_a).expect("run A");
        assert_eq!(s_a.trades.len(), 1);

        // 段2：从账户续跑，只卖（无 qty/frac ⇒ 应卖**恰好等于**段1 的持仓）
        let (b2, d2, _dir2) = fixture(&bars, &["'600000.SH','2024-01-04','sell'"]);
        let cfg_b = Cfg {
            resume_from: Some(acc.clone()),
            ..F
        };
        let s_b = run(&Store::open_ex(&b2, &d2, None).expect("open"), None, &cfg_b).expect("run B");
        assert_eq!(s_b.trades.len(), 1, "{:?}", s_b.rejects);
        assert_eq!(
            s_b.trades[0].qty, s_a.trades[0].qty,
            "缺省全卖必须卖出**恰好**段1 买入的股数（多卖 = 成本基数被凭空放大）"
        );
        assert_eq!(
            s_b.cash_final.to_bits(),
            s_all.cash_final.to_bits(),
            "期末现金逐位一致"
        );
        let _ = std::fs::remove_dir_all(&dir_all);
        let _ = std::fs::remove_dir_all(&dir1);
    }

    /// 验收①：正常回合一轮，逐笔独立公式对拍（费用/滑点/整手/T+1/权益）
    #[test]
    fn manual_roundtrip_matches_hand_calc() {
        let bars = [
            "'000001.SZ','2024-01-02',10.0,10.6,9.9,10.5,1000.0,10000.0",
            "'000001.SZ','2024-01-03',11.0,11.3,10.9,11.2,1000.0,11000.0",
            "'000001.SZ','2024-01-04',12.0,12.6,11.9,12.5,1000.0,12000.0",
        ];
        let dec = [
            "'000001.SZ','2024-01-02','buy'",
            "'000001.SZ','2024-01-03','sell'",
        ];
        let (b, d, dir) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, None, &F).expect("run");

        assert_eq!(s.trades.len(), 2, "应 2 笔成交: {:?}", s.rejects);
        assert!(s.rejects.is_empty(), "不应有拒单: {:?}", s.rejects);

        // --- buy：决策 01-02 → 成交 01-03 开盘 11.0（T+1 开盘）---
        let buy = s.trades.iter().find(|t| t.side == "buy").unwrap();
        assert_eq!(buy.time, "2024-01-03", "buy 成交时点（T+1 开盘）");
        assert_eq!(buy.defers, 0, "无顺延");
        let eff_buy = 11.0 * (1.0 + 1.0 / 10_000.0); // 滑点 1bp 抬价
        let budget = F.capital * F.size_fraction; // 950,000
        let qty = ((budget / 11.0 / 100.0).floor() as i64) * 100;
        assert_eq!(qty, 86_300, "整手推算");
        let gross_buy = eff_buy * qty as f64;
        let fee_buy = (gross_buy * 0.00025).max(5.0);
        assert!(
            (buy.price - eff_buy).abs() < 1e-6,
            "buy 价 {} vs {}",
            buy.price,
            eff_buy
        );
        assert_eq!(buy.qty, qty);
        assert!(
            (buy.gross - gross_buy).abs() < 1e-6,
            "gross {} vs {}",
            buy.gross,
            gross_buy
        );
        assert!(
            (buy.fee - fee_buy).abs() < 0.005,
            "fee {} vs {}",
            buy.fee,
            fee_buy
        );

        // --- sell：决策 01-03 → 成交 01-04 开盘 12.0；D3 收盘 12.5 vs D2 11.2 = 涨停，
        //     但 block_reason 只拦「卖出遇跌停」，故可成交（与 sim_train 口径一致）---
        let sell = s.trades.iter().find(|t| t.side == "sell").unwrap();
        assert_eq!(sell.time, "2024-01-04", "sell 成交时点");
        let eff_sell = 12.0 * (1.0 - 1.0 / 10_000.0);
        let gross_sell = eff_sell * qty as f64;
        let fee_sell = (gross_sell * 0.00025).max(5.0) + gross_sell * 0.0005; // 佣金 + 印花税
        let cost_basis = gross_buy + fee_buy; // FIFO：唯一批次，成本 = 买入全成本
        let net = gross_sell - fee_sell;
        let exp_pnl = net - cost_basis;
        assert_eq!(sell.qty, qty, "全仓卖出（可卖 = 全部批次）");
        assert!(
            (sell.pnl.unwrap_or(0.0) - exp_pnl).abs() < 0.01,
            "pnl {} vs 手算 {}",
            sell.pnl.unwrap_or(0.0),
            exp_pnl
        );

        // --- 现金与费用（独立复算）---
        let exp_cash = F.capital - (gross_buy + fee_buy) + net;
        assert!(
            (s.cash_final - exp_cash).abs() < 0.01,
            "cash_final {} vs 手算 {}",
            s.cash_final,
            exp_cash
        );
        assert!((s.pf_fees - (fee_buy + fee_sell)).abs() < 0.01, "总费用");

        // --- 日级权益曲线：3 点（3 交易日）；末点 = 清仓后现金；中点含持仓 mark ---
        assert_eq!(s.equity.len(), 3, "日级权益点数 = 交易日数: {:?}", s.equity);
        assert!(
            (s.equity.last().unwrap().2 - exp_cash).abs() < 0.01,
            "末点权益"
        );
        let mid = F.capital - (gross_buy + fee_buy) + qty as f64 * 11.2;
        assert!(
            (s.equity[1].2 - mid).abs() < 0.01,
            "D2 权益 {} vs 手算 {}",
            s.equity[1].2,
            mid
        );

        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 2026-10-01（全项目 review 修复）：持仓标的**当日无 bar**（停牌/数据缺口/退市整理）时，
    /// 权益须按**最后可得收盘**估值（mark-to-last），而不是整只不计入 ——
    /// 后者让当天权益只剩现金：实测单只缺一根即造出 max_drawdown=0.95、
    /// annualized=1478 的假暴跌（真实应≈0 回撤），且 rc=0 无任何提示。
    #[test]
    fn equity_marks_to_last_close_when_position_has_no_bar() {
        let bars = [
            "'000001.SZ','2024-01-02',10.0,10.1,9.9,10.0,1000.0,10000.0",
            "'000001.SZ','2024-01-03',10.0,10.1,9.9,10.0,1000.0,10000.0",
            "'000001.SZ','2024-01-04',10.0,10.1,9.9,10.0,1000.0,10000.0",
            "'000001.SZ','2024-01-05',10.0,10.1,9.9,10.0,1000.0,10000.0",
            "'000002.SZ','2024-01-02',20.0,20.2,19.8,20.0,1000.0,20000.0",
            "'000002.SZ','2024-01-03',20.0,20.2,19.8,20.0,1000.0,20000.0",
            // 2024-01-04 故意缺失（模拟停牌）
            "'000002.SZ','2024-01-05',20.0,20.2,19.8,20.0,1000.0,20000.0",
        ];
        let dec = ["'000002.SZ','2024-01-02','buy'"];
        let (b, d, dir) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, None, &F).expect("run");
        assert_eq!(s.trades.len(), 1, "应 1 笔成交: {:?}", s.rejects);

        let eq = |day: &str| {
            s.equity
                .iter()
                .find(|(x, _, _)| x == day)
                .unwrap_or_else(|| panic!("权益缺 {day}"))
                .2
        };
        let e02 = eq("2024-01-02"); // 决策日（未成交）→ 全现金
        let e03 = eq("2024-01-03"); // 成交日 → 持仓按 01-03 收盘 mark
        let e04 = eq("2024-01-04"); // 000002.SZ 无 bar → 应沿用 01-03 收盘
        let e05 = eq("2024-01-05");
        assert!(
            (e04 - e03).abs() < 1e-6,
            "停牌日权益应沿用上一根收盘（mark-to-last）: e03={e03} e04={e04}"
        );
        assert!(
            e04 > 0.5 * e02,
            "停牌日不应塌成只剩现金（修复前 bug 形态）: e02={e02} e04={e04}"
        );
        assert!(
            (e05 - e03).abs() < 1e-6,
            "复牌日价格未变 → 权益应与停牌前一致: e03={e03} e05={e05}"
        );
        assert_eq!(
            s.equity_carry_days, 1,
            "可观测：恰好 1 次 (标的×日) 沿用（000002.SZ @2024-01-04）"
        );

        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 验收①附：close 模式 —— 对齐 sim_train：决策时点那根 bar 当根成交、按 close 定价
    #[test]
    fn close_mode_fills_at_decision_bar() {
        let bars = [
            "'000001.SZ','2024-01-02',10.0,10.6,9.9,10.5,1000.0,10000.0",
            "'000001.SZ','2024-01-03',11.0,11.3,10.9,11.2,1000.0,11000.0",
            "'000001.SZ','2024-01-04',12.0,12.6,11.9,12.5,1000.0,12000.0",
        ];
        let dec = ["'000001.SZ','2024-01-02','buy'"];
        let (b, d, dir) = fixture(&bars, &dec);
        let cfg = Cfg {
            fill_mode: FillMode::Close,
            defer_max: 0, // 对齐 sim_train：约束不过即拒单，不顺延
            ..F
        };
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, None, &cfg).expect("run");
        assert_eq!(s.trades.len(), 1, "应 1 笔成交: {:?}", s.rejects);
        let t = &s.trades[0];
        assert_eq!(
            t.time, "2024-01-02",
            "close 模式 = 决策时点当根成交（非次根）"
        );
        // 定价 = 当根 close 10.5（滑点在 Pf 内 +1bp）；trade.price 是 round_n(_,4) 后的值
        let eff = sim_core::fmt::round_n(10.5 * (1.0 + 1.0 / 10_000.0), 4);
        assert!(
            (t.price - eff).abs() < 1e-9,
            "price {} vs round4(close×(1+slip)) {}",
            t.price,
            eff
        );
        assert_eq!(t.defers, 0);
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 验收①附：涨停顺延（方案 §5.3：约束不过 → 顺延 ≤defer_max）
    #[test]
    fn limit_up_defers_to_next_bar() {
        // D2 收盘 11.2 vs D1 收盘 10.0 = +12% 涨停 → buy 拦下；D3 无封板 → 成交
        let bars = [
            "'000001.SZ','2024-01-02',10.0,10.6,9.9,10.0,1000.0,10000.0",
            "'000001.SZ','2024-01-03',11.0,11.5,10.9,11.2,1000.0,11000.0",
            "'000001.SZ','2024-01-04',11.5,12.0,11.3,11.4,1000.0,11400.0",
        ];
        let dec = ["'000001.SZ','2024-01-02','buy'"];
        let (b, d, dir) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, None, &F).expect("run");
        assert_eq!(s.trades.len(), 1, "应有 1 笔成交: {:?}", s.rejects);
        let t = &s.trades[0];
        assert_eq!(t.time, "2024-01-04", "顺延后的成交 bar");
        assert_eq!(t.defers, 1, "顺延 1 次（D2 涨停拦下）");
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 验收①附：T+1 —— 同一成交日的买入批次不可卖 → 卖出拒单
    #[test]
    fn same_day_sell_rejected_t1() {
        let bars = [
            "'000001.SZ','2024-01-02',10.0,10.6,9.9,10.5,1000.0,10000.0",
            "'000001.SZ','2024-01-03',11.0,11.3,10.9,11.2,1000.0,11000.0",
            "'000001.SZ','2024-01-04',12.0,12.6,11.9,12.5,1000.0,12000.0",
        ];
        // 两条决策同在 01-02 收盘 → 都计划成交于 01-03（同一 bar），排序 buy < sell
        let dec = [
            "'000001.SZ','2024-01-02','buy'",
            "'000001.SZ','2024-01-02','sell'",
        ];
        let (b, d, dir) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, None, &F).expect("run");
        assert_eq!(s.trades.len(), 1, "仅买成交: {:?}", s.trades);
        assert_eq!(s.rejects.len(), 1, "卖应拒单: {:?}", s.rejects);
        assert!(
            s.rejects[0].reason.contains("T+1"),
            "拒单原因含 T+1: {}",
            s.rejects[0].reason
        );
        assert_eq!(s.rejects[0].side, "sell");
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 验收①附：停牌（vol=0）顺延到有成交的 bar
    #[test]
    fn suspension_defers() {
        let bars = [
            "'000001.SZ','2024-01-02',10.0,10.6,9.9,10.5,1000.0,10000.0",
            "'000001.SZ','2024-01-03',11.0,11.3,10.9,11.2,0.0,0.0",
            "'000001.SZ','2024-01-04',11.5,12.0,11.3,11.6,1000.0,11600.0",
        ];
        let dec = ["'000001.SZ','2024-01-02','buy'"];
        let (b, d, dir) = fixture(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, None, &F).expect("run");
        assert_eq!(s.trades[0].defers, 1, "顺延 1 次（停牌）");
        let _ = std::fs::remove_dir_all(&dir);
    }

    // -----------------------------------------------------------------------
    // manage 契约 v2（2026-09-24）：qty 协议 / 槽位 / 同刻卖先买 / 状态三件套
    // -----------------------------------------------------------------------

    /// 带 qty 列的决策 fixture（qty 可为 NULL）
    fn fixture_qty(bars_rows: &[&str], dec_rows: &[&str]) -> (String, String, String) {
        let n = SEQ.fetch_add(1, Ordering::SeqCst);
        let dir = std::env::temp_dir().join(format!("strategy_rs_q{}_{}", std::process::id(), n));
        std::fs::create_dir_all(&dir).unwrap();
        let rows = |rs: &[&str]| -> String {
            rs.iter()
                .map(|r| format!("({r})"))
                .collect::<Vec<_>>()
                .join(",")
        };
        let bars = dir
            .join(format!("b{n}.parquet"))
            .to_string_lossy()
            .to_string();
        let dec = dir
            .join(format!("d{n}.parquet"))
            .to_string_lossy()
            .to_string();
        let con = duckdb::Connection::open(":memory:").unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v\
                 (ts_code, time, open, high, low, close, vol, amount)) \
                 TO '{}' (FORMAT PARQUET)",
                rows(bars_rows),
                bars.replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v(ts_code, time, action, qty)) \
                 TO '{}' (FORMAT PARQUET)",
                rows(dec_rows),
                dec.replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        (bars, dec, dir.to_string_lossy().to_string())
    }

    /// qty 协议：显式买入（lot 取整）/ 部分卖出（剩余持仓）+ 非法 qty 拒单
    #[test]
    fn qty_protocol_partial_sell_and_explicit_buy() {
        let bars = [
            "'000001.SZ','2024-01-02',10.0,10.6,9.9,10.5,1000.0,10000.0",
            "'000001.SZ','2024-01-03',11.0,11.3,10.9,11.2,1000.0,11000.0",
            "'000001.SZ','2024-01-04',12.0,12.6,11.9,12.5,1000.0,12000.0",
            "'000001.SZ','2024-01-05',13.0,13.2,12.8,13.1,1000.0,13000.0",
        ];
        // 显式买入 1050 股 → lot 取整 1000；D3 部分卖 400 → D4 卖剩余
        let dec = [
            "'000001.SZ','2024-01-02','buy',1050",
            "'000001.SZ','2024-01-03','sell',400",
            "'000001.SZ','2024-01-04','sell',NULL",
        ];
        let (b, d, dir) = fixture_qty(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, None, &F).expect("run");
        assert!(s.rejects.is_empty(), "不应有拒单: {:?}", s.rejects);
        assert_eq!(s.trades.len(), 3, "买 + 部分卖 + 全卖");
        assert_eq!(s.trades[0].qty, 1000, "显式 1050 → lot 取整 1000");
        assert_eq!(s.trades[1].qty, 400, "部分卖出 400");
        assert_eq!(s.trades[2].qty, 600, "剩余 600 全卖");

        // 非法 qty：0 与 不足一手 → 拒单（原因含 qty 非法）
        let dec2 = [
            "'000001.SZ','2024-01-02','buy',0",
            "'000001.SZ','2024-01-02','buy',50",
        ];
        let (b2, d2, dir2) = fixture_qty(&bars, &dec2);
        let store2 = Store::open_ex(&b2, &d2, None).expect("open");
        let s2 = run(&store2, None, &F).expect("run");
        assert_eq!(s2.trades.len(), 0, "全部拒单");
        assert_eq!(s2.rejects.len(), 2);
        assert!(s2.rejects.iter().all(|r| r.reason.contains("qty 非法")));
        let _ = std::fs::remove_dir_all(&dir);
        let _ = std::fs::remove_dir_all(&dir2);
    }

    /// 槽位机制：--max-positions 拦截新标的，加仓不占新槽
    #[test]
    fn max_positions_slots() {
        let bars = [
            "'000001.SZ','2024-01-02',10.0,10.6,9.9,10.5,1000.0,10000.0",
            "'000001.SZ','2024-01-03',10.0,10.6,9.9,10.5,1000.0,10000.0",
            "'000002.SZ','2024-01-02',10.0,10.6,9.9,10.5,1000.0,10000.0",
            "'000002.SZ','2024-01-03',10.0,10.6,9.9,10.5,1000.0,10000.0",
            "'000003.SZ','2024-01-02',10.0,10.6,9.9,10.5,1000.0,10000.0",
            "'000003.SZ','2024-01-03',10.0,10.6,9.9,10.5,1000.0,10000.0",
        ];
        // 三只同刻决策 + 000001 再加仓一次 → max=2：001/002 成交、003 拒、001 加仓放行
        let dec = [
            "'000001.SZ','2024-01-02','buy',1000",
            "'000001.SZ','2024-01-02','buy',1000",
            "'000002.SZ','2024-01-02','buy',1000",
            "'000003.SZ','2024-01-02','buy',1000",
        ];
        let (b, d, dir) = fixture_qty(&bars, &dec);
        let cfg = Cfg {
            max_positions: 2,
            ..F
        };
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, None, &cfg).expect("run");
        assert_eq!(s.trades.len(), 3, "001×2 + 002: {:?}", s.rejects);
        assert_eq!(s.rejects.len(), 1, "003 应被槽位拦截");
        assert!(
            s.rejects[0].reason.contains("仓位已满"),
            "{}",
            s.rejects[0].reason
        );
        assert_eq!(s.rejects[0].ts_code, "000003.SZ");
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 带 prio 列的决策 fixture（ts_code, time, action, qty, prio）
    fn fixture_prio(bars_rows: &[&str], dec_rows: &[&str]) -> (String, String, String) {
        let n = SEQ.fetch_add(1, Ordering::SeqCst);
        let dir = std::env::temp_dir().join(format!("strategy_rs_p{}_{}", std::process::id(), n));
        std::fs::create_dir_all(&dir).unwrap();
        let rows = |rs: &[&str]| -> String {
            rs.iter()
                .map(|r| format!("({r})"))
                .collect::<Vec<_>>()
                .join(",")
        };
        let bars = dir
            .join(format!("b{n}.parquet"))
            .to_string_lossy()
            .to_string();
        let dec = dir
            .join(format!("d{n}.parquet"))
            .to_string_lossy()
            .to_string();
        let con = duckdb::Connection::open(":memory:").unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v\
                 (ts_code, time, open, high, low, close, vol, amount)) \
                 TO '{}' (FORMAT PARQUET)",
                rows(bars_rows),
                bars.replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v(ts_code, time, action, qty, prio)) \
                 TO '{}' (FORMAT PARQUET)",
                rows(dec_rows),
                dec.replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        (bars, dec, dir.to_string_lossy().to_string())
    }

    /// prio 深度选股：同刻多买 + 槽位限制 → 按 prio 升序成交（003 最优先）
    #[test]
    fn prio_ranking_same_day() {
        let bars = [
            "'000001.SZ','2024-01-02',10.0,10.6,9.9,10.5,1000.0,10000.0",
            "'000001.SZ','2024-01-03',10.0,10.6,9.9,10.5,1000.0,10000.0",
            "'000002.SZ','2024-01-02',10.0,10.6,9.9,10.5,1000.0,10000.0",
            "'000002.SZ','2024-01-03',10.0,10.6,9.9,10.5,1000.0,10000.0",
            "'000003.SZ','2024-01-02',10.0,10.6,9.9,10.5,1000.0,10000.0",
            "'000003.SZ','2024-01-03',10.0,10.6,9.9,10.5,1000.0,10000.0",
        ];
        // 同刻三买，prio：003(0.5) < 002(1.5) < 001(2.5)；max=2 → 成交 003/002。
        // 若排序仍按 ts_code 字母序则会成交 001/002 —— 本测试恰好区分两种序。
        let dec = [
            "'000001.SZ','2024-01-02','buy',NULL,2.5",
            "'000002.SZ','2024-01-02','buy',NULL,1.5",
            "'000003.SZ','2024-01-02','buy',NULL,0.5",
        ];
        let (b, d, dir) = fixture_prio(&bars, &dec);
        let cfg = Cfg {
            max_positions: 2,
            ..F
        };
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, None, &cfg).expect("run");
        let bought: Vec<&str> = s.trades.iter().map(|t| t.ts_code.as_str()).collect();
        assert!(
            bought.contains(&"000003.SZ") && bought.contains(&"000002.SZ"),
            "prio 升序应先成交 003/002: {:?}",
            s.trades
        );
        assert!(
            !bought.contains(&"000001.SZ"),
            "001 prio 最大应被槽位拦截: {:?}",
            s.trades
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 同刻卖先于买：卖出释放现金供同刻买入（close 模式，成交时点相同）
    #[test]
    fn same_instant_sell_before_buy() {
        let bars = [
            "'000001.SZ','2024-01-02',10.0,10.6,9.9,10.0,1000.0,10000.0",
            "'000001.SZ','2024-01-03',10.0,10.6,9.9,10.0,1000.0,10000.0",
            "'000002.SZ','2024-01-02',10.0,10.6,9.9,10.0,1000.0,10000.0",
            "'000002.SZ','2024-01-03',10.0,10.6,9.9,10.0,1000.0,10000.0",
        ];
        // D1 买 001（95% 现金）；D2 同刻 卖 001 + 买 002 —— 不先卖则 002 资金不足
        let dec = [
            "'000001.SZ','2024-01-02','buy',NULL",
            "'000001.SZ','2024-01-03','sell',NULL",
            "'000002.SZ','2024-01-03','buy',NULL",
        ];
        let (b, d, dir) = fixture_qty(&bars, &dec);
        let cfg = Cfg {
            fill_mode: FillMode::Close,
            defer_max: 0,
            ..F
        };
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, None, &cfg).expect("run");
        assert_eq!(s.trades.len(), 3, "三笔全成交: {:?}", s.rejects);
        assert!(s.rejects.is_empty(), "无拒单（卖先于买释放现金）");
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// frac 协议（契约 v2 修订）：买入按现金比例 / 卖出按可卖量比例（相对真实持仓）；非法 frac 拒单
    #[test]
    fn frac_protocol_partial_and_buy() {
        let bars = [
            "'000001.SZ','2024-01-02',10.0,10.6,9.9,10.5,1000.0,10000.0",
            "'000001.SZ','2024-01-03',11.0,11.3,10.9,11.2,1000.0,11000.0",
            "'000001.SZ','2024-01-04',12.0,12.6,11.9,12.5,1000.0,12000.0",
            "'000001.SZ','2024-01-05',13.0,13.2,12.8,13.1,1000.0,13000.0",
        ];
        let n = SEQ.fetch_add(1, Ordering::SeqCst);
        let dir = std::env::temp_dir().join(format!("strategy_rs_f{}_{}", std::process::id(), n));
        std::fs::create_dir_all(&dir).unwrap();
        let rows = |rs: &[&str]| -> String {
            rs.iter()
                .map(|r| format!("({r})"))
                .collect::<Vec<_>>()
                .join(",")
        };
        let b = dir.join("b.parquet").to_string_lossy().to_string();
        let d = dir.join("d.parquet").to_string_lossy().to_string();
        let con = duckdb::Connection::open(":memory:").unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v\
                 (ts_code, time, open, high, low, close, vol, amount)) TO '{}' (FORMAT PARQUET)",
                rows(&bars),
                b.replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v(ts_code, time, action, qty, frac)) \
                 TO '{}' (FORMAT PARQUET)",
                rows(&[
                    "'000001.SZ','2024-01-02','buy',NULL,0.5",
                    "'000001.SZ','2024-01-03','sell',NULL,0.5",
                    "'000001.SZ','2024-01-04','sell',NULL,NULL",
                ]),
                d.replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, None, &F).expect("run");
        assert!(s.rejects.is_empty(), "不应有拒单: {:?}", s.rejects);
        assert_eq!(s.trades.len(), 3);
        // buy frac=0.5：budget = 1e6×0.5 = 500000 → 11.0011 价 → floor(500000/11.0011/100)*100
        let exp_buy =
            ((500_000.0f64 / (11.0f64 * (1.0 + 1.0 / 10_000.0)) / 100.0).floor() as i64) * 100;
        assert_eq!(s.trades[0].qty, exp_buy, "frac 买入按现金比例");
        // sell frac=0.5：卖可卖量的一半（lot 取整）
        let exp_half = ((exp_buy / 2) / 100) * 100;
        assert_eq!(s.trades[1].qty, exp_half, "frac 卖出按可卖量比例");
        assert_eq!(s.trades[2].qty, exp_buy - exp_half, "剩余全卖");
        let _ = std::fs::remove_dir_all(&dir);

        // 非法 frac → 拒单（同一 bars，非法 frac=1.5 的买单）
        let n2 = SEQ.fetch_add(1, Ordering::SeqCst);
        let dir2 = std::env::temp_dir().join(format!("strategy_rs_f{}_{}", std::process::id(), n2));
        std::fs::create_dir_all(&dir2).unwrap();
        let b2 = dir2.join("b.parquet").to_string_lossy().to_string();
        let d2 = dir2.join("d.parquet").to_string_lossy().to_string();
        let con2 = duckdb::Connection::open(":memory:").unwrap();
        con2.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v\
                 (ts_code, time, open, high, low, close, vol, amount)) TO '{}' (FORMAT PARQUET)",
                rows(&bars),
                b2.replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        con2.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v(ts_code, time, action, qty, frac)) \
                 TO '{}' (FORMAT PARQUET)",
                rows(&["'000001.SZ','2024-01-02','buy',NULL,1.5"]),
                d2.replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        let store2 = Store::open_ex(&b2, &d2, None).expect("open");
        let s2 = run(&store2, None, &F).expect("run");
        assert_eq!(s2.trades.len(), 0);
        assert_eq!(s2.rejects.len(), 1);
        assert!(
            s2.rejects[0].reason.contains("frac 非法"),
            "{}",
            s2.rejects[0].reason
        );
        let _ = std::fs::remove_dir_all(&dir2);
    }

    /// 状态三件套：positions 逐 bar 重放（entry_price/entry_date）、equity 与权益一致
    #[test]
    fn emit_state_three_files() {
        let bars = [
            "'000001.SZ','2024-01-02',10.0,10.6,9.9,10.5,1000.0,10000.0",
            "'000001.SZ','2024-01-03',11.0,11.3,10.9,11.2,1000.0,11000.0",
            "'000001.SZ','2024-01-04',12.0,12.6,11.9,12.5,1000.0,12000.0",
        ];
        let dec = [
            "'000001.SZ','2024-01-02','buy',1000",
            "'000001.SZ','2024-01-03','sell',NULL",
        ];
        let (b, d, dir) = fixture_qty(&bars, &dec);
        let sdir = std::path::Path::new(&dir).join("state");
        let sdir_s = sdir.to_string_lossy().replace('\\', "/");
        let cfg = Cfg {
            emit_state: Some(sdir_s.clone()),
            ..F
        };
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, None, &cfg).expect("run");
        let st = s.state.expect("state info");
        assert_eq!(st.trades, 2);
        assert_eq!(st.equity_days, 3);

        let con = duckdb::Connection::open(":memory:").unwrap();
        // positions：买入成交 D2 → 仅 D2 一行持仓（D3 卖出成交后清空）
        let (n, qty, eprice, edate, close): (i64, i64, f64, String, f64) = con
            .query_row(
                &format!(
                    "SELECT count(*), any_value(qty), any_value(entry_price), \
                     any_value(entry_date), any_value(close) \
                     FROM read_parquet('{sdir_s}/positions.parquet')"
                ),
                [],
                |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?, r.get(4)?)),
            )
            .unwrap();
        assert_eq!(n, 1, "仅买入成交日一行持仓");
        assert_eq!(qty, 1000);
        assert_eq!(edate, "2024-01-03", "entry_date = 成交日");
        let eff_buy = 11.0 * (1.0 + 1.0 / 10_000.0);
        assert!(
            (eprice - eff_buy).abs() < 1e-6,
            "entry_price {} vs {}",
            eprice,
            eff_buy
        );
        assert!((close - 11.2).abs() < 1e-9, "close = D2 收盘");
        // equity：与 Summary 权益逐点一致
        let eq: Vec<(String, f64)> = {
            let mut stmt = con
                .prepare(&format!(
                    "SELECT date, equity FROM read_parquet('{sdir_s}/equity.parquet') ORDER BY date"
                ))
                .unwrap();
            let it = stmt.query_map([], |r| Ok((r.get(0)?, r.get(1)?))).unwrap();
            it.flatten().collect()
        };
        assert_eq!(eq.len(), s.equity.len());
        for ((d1, v1), (d2, _, v2)) in eq.iter().zip(s.equity.iter()) {
            assert_eq!(d1, d2);
            assert!((v1 - v2).abs() < 1e-9, "equity {v1} vs {v2}");
        }
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 三文件 fixture（双快照）：bars（日线）+ intraday（分钟）+ decisions（time=VARCHAR 时刻）
    fn fixture3(
        bars_rows: &[&str],
        intra_rows: &[&str],
        dec_rows: &[&str],
    ) -> (String, String, String, String) {
        let n = SEQ.fetch_add(1, Ordering::SeqCst);
        let dir = std::env::temp_dir().join(format!("strategy_rs_t{}_{}", std::process::id(), n));
        std::fs::create_dir_all(&dir).unwrap();
        let rows = |rs: &[&str]| -> String {
            rs.iter()
                .map(|r| format!("({r})"))
                .collect::<Vec<_>>()
                .join(",")
        };
        let p = |name: &str| -> String {
            dir.join(format!("{name}{n}.parquet"))
                .to_string_lossy()
                .to_string()
        };
        let (bars, intra, dec) = (p("b"), p("i"), p("d"));
        let con = duckdb::Connection::open(":memory:").unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v\
                 (ts_code, time, open, high, low, close, vol, amount)) \
                 TO '{}' (FORMAT PARQUET)",
                rows(bars_rows),
                bars.replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v\
                 (ts_code, time, open, high, low, close, vol, amount)) \
                 TO '{}' (FORMAT PARQUET)",
                rows(intra_rows),
                intra.replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v(ts_code, time, action)) \
                 TO '{}' (FORMAT PARQUET)",
                rows(dec_rows),
                dec.replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        (bars, intra, dec, dir.to_string_lossy().to_string())
    }

    /// 2026-10-01（全项目 review 修复）：双快照模式下成交可落在**日线窗之外**
    /// （`sources.py` 的分钟窗 = 决策日 + 41 交易日，故意越过日线窗）。
    /// 原实现权益横轴只取日线交易日 → 越界成交**永不入账**：同一 envelope 里
    /// `cash_final` 与 `equity_final` 差掉全部仓位资金、`max_drawdown` 恒 0，
    /// 而日线单快照同场景是**显性拒单** —— 两种数据源语义不一致且无提示。
    #[test]
    fn intraday_trade_beyond_daily_window_enters_equity() {
        let bars = [
            "'000001.SZ','2024-01-02',10.0,10.1,9.9,10.0,1000.0,10000.0",
            "'000001.SZ','2024-01-03',10.0,10.1,9.9,10.0,1000.0,10000.0",
            // 日线快照止于 01-03；01-04 只有分钟快照
        ];
        let intra = [
            "'000001.SZ','2024-01-03 15:00:00',10.0,10.1,9.9,10.0,100.0,1000.0",
            // 决策 01-03 15:00 → 下一根 = 01-04 09:35（日线窗之外）
            "'000001.SZ','2024-01-04 09:35:00',10.0,10.1,9.9,10.0,100.0,1000.0",
        ];
        let dec = ["'000001.SZ','2024-01-03 15:00:00','buy'"];
        let (b, i, d, dir) = fixture3(&bars, &intra, &dec);
        let store = Store::open_ex(&b, &d, Some(&i)).expect("open");
        let s = run(
            &store,
            Some(&store.load_intraday_inmem(1_000_000, &[]).unwrap()),
            &F,
        )
        .expect("run");

        assert_eq!(s.trades.len(), 1, "应 1 笔成交: {:?}", s.rejects);
        assert_eq!(s.trades[0].date, "2024-01-04", "成交落在日线窗之外");
        assert_eq!(s.equity.len(), 3, "权益横轴 = 日线 2 天 ∪ 越界成交日 1 天");
        let (last_day, last_cash, last_eq) = s.equity.last().unwrap().clone();
        assert_eq!(last_day, "2024-01-04", "权益横轴应并入越界成交日");
        assert!(
            (last_cash - s.cash_final).abs() < 1e-6,
            "账须平：equity 现金分量 {last_cash} vs cash_final {}（修复前权益止于日线窗末，\
             买入扣款完全不入账）",
            s.cash_final
        );
        assert!(
            last_eq > last_cash + 1.0,
            "越界持仓市值须计入（越界日无日线 bar → mark-to-last）: cash={last_cash} eq={last_eq}"
        );
        assert_eq!(s.equity_days_extended, 1, "可观测：并入 1 个越界成交日");

        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 双快照分钟撮合算例：决策刻度 = 分钟（信号日 15:00 / 触发桶 label），
    /// 成交只在 intraday 序列上找；日线 bars 仅供权益/prev_close/持仓重放。
    #[test]
    fn intraday_dual_snapshot_fills_on_minute_bars() {
        let bars = [
            "'000001.SZ','2024-01-02',10.0,10.6,9.9,10.5,1000.0,10000.0",
            "'000001.SZ','2024-01-03',11.0,11.3,10.9,11.2,1000.0,11000.0",
            "'000001.SZ','2024-01-04',12.0,12.6,11.9,12.5,1000.0,12000.0",
        ];
        let intra = [
            // 01-03 尾桶（决策 01-02 15:00 → 下一根 = 01-03 09:35）
            "'000001.SZ','2024-01-03 09:35:00',11.0,11.1,10.9,11.0,100.0,1100.0",
            "'000001.SZ','2024-01-03 15:00:00',11.1,11.2,11.0,11.2,100.0,1120.0",
            // 01-04：卖出决策 10:05 → 下一根 = 10:10 桶
            "'000001.SZ','2024-01-04 09:35:00',12.0,12.1,11.9,12.0,100.0,1200.0",
            "'000001.SZ','2024-01-04 10:05:00',12.1,12.2,12.0,12.1,100.0,1210.0",
            "'000001.SZ','2024-01-04 10:10:00',12.3,12.4,12.2,12.3,100.0,1230.0",
            "'000001.SZ','2024-01-04 15:00:00',12.4,12.5,12.3,12.5,100.0,1250.0",
        ];
        let dec = [
            "'000001.SZ','2024-01-02 15:00:00','buy'",
            "'000001.SZ','2024-01-04 10:05:00','sell'",
        ];
        let (b, i, d, dir) = fixture3(&bars, &intra, &dec);
        let store = Store::open_ex(&b, &d, Some(&i)).expect("open");
        let s = run(
            &store,
            Some(&store.load_intraday_inmem(1_000_000, &[]).unwrap()),
            &F,
        )
        .expect("run");

        assert!(s.rejects.is_empty(), "不应有拒单: {:?}", s.rejects);
        assert_eq!(s.trades.len(), 2);
        let buy = &s.trades[0];
        assert_eq!(buy.side, "buy");
        assert_eq!(buy.time, "2024-01-03 09:35:00", "buy = T+1 首根 5min 桶");
        // trade.price 是 round_n(_,4) 后的成交价(对齐实盘 0.0001 精度;见 limit_up_defers_to_next_bar)
        // —— 断言须比 round_n 后的期望,裸值会差 3e-5(f1102f5 遗留,2026-09-26 审查修复)
        let eff_buy = sim_core::fmt::round_n(11.0 * (1.0 + 1.0 / 10_000.0), 4);
        assert!((buy.price - eff_buy).abs() < 1e-9);
        let sell = &s.trades[1];
        assert_eq!(sell.side, "sell");
        assert_eq!(
            sell.time, "2024-01-04 10:10:00",
            "sell = 决策桶的下一根 5min 桶"
        );
        let eff_sell = sim_core::fmt::round_n(12.3 * (1.0 - 1.0 / 10_000.0), 4);
        assert!((sell.price - eff_sell).abs() < 1e-9);
        // 权益曲线仍按日线（trading_days 来自日线 bars）
        assert_eq!(s.equity.len(), 3, "权益按日线 3 个交易日采样");
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 分钟频顺延按**交易日**计数：同日多根 block 只算 1 天（defer_max 语义恒为天数）。
    #[test]
    fn intraday_defer_counts_by_trading_day() {
        let bars = [
            "'000001.SZ','2024-01-02',10.0,10.6,9.9,10.5,1000.0,10000.0",
            "'000001.SZ','2024-01-03',11.55,11.55,11.55,11.55,1000.0,11000.0",
            "'000001.SZ','2024-01-04',12.0,12.6,11.9,12.5,1000.0,12000.0",
        ];
        // 01-03 全天一字涨停（close = prev_close×1.1 = 11.55）→ 4 根全 block，只算 1 天；
        // 01-04 首根正常 → 成交，defers = 1（跨 1 日）
        let intra = [
            "'000001.SZ','2024-01-03 09:35:00',11.55,11.55,11.55,11.55,100.0,1155.0",
            "'000001.SZ','2024-01-03 10:00:00',11.55,11.55,11.55,11.55,100.0,1155.0",
            "'000001.SZ','2024-01-03 14:55:00',11.55,11.55,11.55,11.55,100.0,1155.0",
            "'000001.SZ','2024-01-03 15:00:00',11.55,11.55,11.55,11.55,100.0,1155.0",
            "'000001.SZ','2024-01-04 09:35:00',12.0,12.1,11.9,12.0,100.0,1200.0",
        ];
        let dec = ["'000001.SZ','2024-01-02 15:00:00','buy'"];
        let (b, i, d, dir) = fixture3(&bars, &intra, &dec);
        let store = Store::open_ex(&b, &d, Some(&i)).expect("open");
        let s = run(
            &store,
            Some(&store.load_intraday_inmem(1_000_000, &[]).unwrap()),
            &F,
        )
        .expect("run");
        assert!(s.rejects.is_empty(), "次日即应成交: {:?}", s.rejects);
        let buy = &s.trades[0];
        assert_eq!(buy.time, "2024-01-04 09:35:00");
        assert_eq!(buy.defers, 1, "同日 4 根 block 只计 1 天顺延");
        let _ = std::fs::remove_dir_all(&dir);
    }

    // -----------------------------------------------------------------------
    // 信号/撮合双视图（2026-09-29）：raw_* 列 → 撮合价/涨跌停/市值走原始价；
    // 无 raw 列的旧 bars 逐位兼容（回退分支见 Bar::exec_open/exec_close）
    // -----------------------------------------------------------------------

    /// 双视图 bars fixture（13 列 = 8 必需 + raw 四列 + adj_factor）+ decisions（3 列）
    fn fixture_raw(bars_rows: &[&str], dec_rows: &[&str]) -> (String, String, String) {
        let n = SEQ.fetch_add(1, Ordering::SeqCst);
        let dir = std::env::temp_dir().join(format!("strategy_rs_r{}_{}", std::process::id(), n));
        std::fs::create_dir_all(&dir).unwrap();
        let rows = |rs: &[&str]| -> String {
            rs.iter()
                .map(|r| format!("({r})"))
                .collect::<Vec<_>>()
                .join(",")
        };
        let bars = dir
            .join(format!("b{n}.parquet"))
            .to_string_lossy()
            .to_string();
        let dec = dir
            .join(format!("d{n}.parquet"))
            .to_string_lossy()
            .to_string();
        let con = duckdb::Connection::open(":memory:").unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v\
                 (ts_code, time, open, high, low, close, \
                 raw_open, raw_high, raw_low, raw_close, adj_factor, vol, amount)) \
                 TO '{}' (FORMAT PARQUET)",
                rows(bars_rows),
                bars.replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v(ts_code, time, action)) \
                 TO '{}' (FORMAT PARQUET)",
                rows(dec_rows),
                dec.replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        (bars, dec, dir.to_string_lossy().to_string())
    }

    /// 撮合价取自 **raw_open**（原始价）：后复权 = 原始价 × 8，误用后复权 open 会差 8 倍
    #[test]
    fn fill_price_uses_raw_open_and_raw_mark() {
        // adj_factor 恒 8；D1 raw close 10.5 → D2 raw close 11.2 = +6.7%（非涨停，可成交）
        let bars = [
            "'000001.SZ','2024-01-02',80.0,84.0,79.2,84.0,10.0,10.5,9.9,10.5,8.0,1000.0,10000.0",
            "'000001.SZ','2024-01-03',88.0,90.4,87.2,89.6,11.0,11.3,10.9,11.2,8.0,1000.0,11000.0",
        ];
        let dec = ["'000001.SZ','2024-01-02','buy'"];
        let (b, d, dir) = fixture_raw(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, None, &F).expect("run");
        assert!(s.rejects.is_empty(), "不应有拒单: {:?}", s.rejects);
        assert_eq!(s.trades.len(), 1);
        let t = &s.trades[0];
        assert_eq!(t.time, "2024-01-03", "NextOpen：决策次根成交");
        // 成交价 = round_n(raw_open 11.0 × (1+滑点 1bp), 4)；误用后复权 open 88.0 会得 88.0088
        let eff = sim_core::fmt::round_n(11.0 * (1.0 + 1.0 / 10_000.0), 4);
        assert!(
            (t.price - eff).abs() < 1e-9,
            "成交价 {} vs 原始价推算 {}",
            t.price,
            eff
        );
        // 手数同样按原始价推（95 万 / 11.0 → 863 手）；误用 88.0 只会得 10700 股
        assert_eq!(t.qty, 86_300, "手数须按原始价算");
        // 权益 mark = raw_close × 股数（误用后复权 89.6 → 权益 7.7M 级）
        let exp_eq = s.cash_final + 86_300.0 * 11.2;
        assert!(
            (s.equity.last().unwrap().2 - exp_eq).abs() < 0.01,
            "权益 {} vs 原始价 mark {}",
            s.equity.last().unwrap().2,
            exp_eq
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 涨跌停判定用**原始价**：除权日 adj_factor 变化（8 → 4）时后复权口径与原始价口径
    /// 给出**相反**结论 —— 只有两侧同用原始价才判得对（若用错会误判）
    #[test]
    fn limit_check_uses_raw_close_across_factor_change() {
        // D1: f=8 → 后复权 80.0 / 原始价 10.0
        // D2: f=4 → 后复权 46.0 / 原始价 11.5 → 原始价 +15% = 涨停（拦买）；后复权 46/80 = −42.5% = 跌停（不拦买）
        // D3: f=4 → 后复权 46.4 / 原始价 11.6 → 原始价 +0.87%（放行）；后复权 46.4 vs 原始价前收 11.5 = +303%（会误拦）
        let bars = [
            "'000001.SZ','2024-01-02',79.2,80.8,78.4,80.0,9.9,10.1,9.8,10.0,8.0,1000.0,10000.0",
            "'000001.SZ','2024-01-03',45.6,46.4,45.2,46.0,11.4,11.6,11.3,11.5,4.0,1000.0,11000.0",
            "'000001.SZ','2024-01-04',46.4,47.2,46.0,46.4,11.6,11.8,11.5,11.6,4.0,1000.0,12000.0",
        ];
        let dec = ["'000001.SZ','2024-01-02','buy'"];
        let (b, d, dir) = fixture_raw(&bars, &dec);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, None, &F).expect("run");
        assert_eq!(s.trades.len(), 1, "应顺延到 D3 成交: {:?}", s.rejects);
        let t = &s.trades[0];
        assert_eq!(t.time, "2024-01-04", "D2 原始价涨停被拦、D3 放行");
        assert_eq!(
            t.defers, 1,
            "顺延 1 天（D2 原始价 +15% 涨停）—— 用后复权口径会得 0（误判跌停放行）"
        );
        let eff = sim_core::fmt::round_n(11.6 * (1.0 + 1.0 / 10_000.0), 4);
        assert!(
            (t.price - eff).abs() < 1e-9,
            "成交价取 D3 raw_open 11.6: {}",
            t.price
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 兼容性硬指标：无 raw 列的旧 bars 与「raw 列 == 信号价」（adj_factor=1）的双视图 bars
    /// **逐位一致** —— 证明 raw 分支是纯回退、且改造没动无 raw 分支的任何一位
    #[test]
    fn legacy_without_raw_is_bitwise_identical_to_raw_equal_values() {
        let legacy = [
            "'000001.SZ','2024-01-02',10.0,10.6,9.9,10.5,1000.0,10000.0",
            "'000001.SZ','2024-01-03',11.0,11.3,10.9,11.2,1000.0,11000.0",
            "'000001.SZ','2024-01-04',12.0,12.6,11.9,12.5,1000.0,12000.0",
        ];
        // 同一组价原样复制进 raw 列（因子 1 → 两套视图经济含义完全相同）
        let dual = [
            "'000001.SZ','2024-01-02',10.0,10.6,9.9,10.5,10.0,10.6,9.9,10.5,1.0,1000.0,10000.0",
            "'000001.SZ','2024-01-03',11.0,11.3,10.9,11.2,11.0,11.3,10.9,11.2,1.0,1000.0,11000.0",
            "'000001.SZ','2024-01-04',12.0,12.6,11.9,12.5,12.0,12.6,11.9,12.5,1.0,1000.0,12000.0",
        ];
        let dec = [
            "'000001.SZ','2024-01-02','buy'",
            "'000001.SZ','2024-01-03','sell'",
        ];
        let (b1, d1, dir1) = fixture(&legacy, &dec);
        let (b2, d2, dir2) = fixture_raw(&dual, &dec);
        let s1 = run(&Store::open_ex(&b1, &d1, None).expect("open"), None, &F).expect("run");
        let s2 = run(&Store::open_ex(&b2, &d2, None).expect("open"), None, &F).expect("run");

        assert_eq!(s1.trades.len(), s2.trades.len(), "成交笔数须一致");
        for (x, y) in s1.trades.iter().zip(s2.trades.iter()) {
            assert_eq!(x.time, y.time);
            assert_eq!(x.side, y.side);
            assert_eq!(x.qty, y.qty);
            assert_eq!(x.price.to_bits(), y.price.to_bits(), "成交价逐位");
            assert_eq!(x.gross.to_bits(), y.gross.to_bits(), "成交金额逐位");
            assert_eq!(x.fee.to_bits(), y.fee.to_bits(), "费用逐位");
            assert_eq!(x.pnl.map(f64::to_bits), y.pnl.map(f64::to_bits), "盈亏逐位");
            assert_eq!(x.defers, y.defers);
        }
        assert_eq!(s1.rejects.len(), s2.rejects.len(), "拒单数须一致");
        assert_eq!(
            s1.cash_final.to_bits(),
            s2.cash_final.to_bits(),
            "期末现金逐位"
        );
        assert_eq!(s1.pf_fees.to_bits(), s2.pf_fees.to_bits(), "总费用逐位");
        assert_eq!(s1.equity.len(), s2.equity.len());
        for ((da, ca, ea), (db, cb, eb)) in s1.equity.iter().zip(s2.equity.iter()) {
            assert_eq!(da, db, "权益横轴日期");
            assert_eq!(ca.to_bits(), cb.to_bits(), "日现金逐位");
            assert_eq!(ea.to_bits(), eb.to_bits(), "日权益逐位");
        }
        let _ = std::fs::remove_dir_all(&dir1);
        let _ = std::fs::remove_dir_all(&dir2);
    }

    // -----------------------------------------------------------------------
    // 除权除息会计层（2026-09-29，复权口径改造 ③-3）
    //
    // 连续性容差恒用 **新股数 × 0.005 元**：交易所除权参考价保留 2 位小数 → 每股最多
    // ±0.005 元的取整误差，乘以新股数即"市值 + 现金"连续性的合法上限；用绝对阈值会把
    // 正常的取整误差误判成 bug（POC `_poc_会计层.py` 实测结论，本项目口径正本）。
    // -----------------------------------------------------------------------

    /// 带除权除息事件表的 fixture → (bars, decisions, xdxr 目录, 临时目录)。
    ///
    /// 事件表列与落盘正本 `fact\xdxr\<年>.parquet` 一致（多带 category 列 → 顺带验证
    /// 额外列放行）；`ex_date` 写 `YYYYMMDD` 字符串（表的原始口径，装载层负责归一化成 ISO）；
    /// 决策表带 qty 列（显式股数，便于逐股断言）。
    fn fixture_ca(
        bars_rows: &[&str],
        dec_rows: &[&str],
        xdxr_rows: &[&str],
    ) -> (String, String, String, String) {
        let n = SEQ.fetch_add(1, Ordering::SeqCst);
        let dir = std::env::temp_dir().join(format!("strategy_rs_ca{}_{}", std::process::id(), n));
        std::fs::create_dir_all(&dir).unwrap();
        let rows = |rs: &[&str]| -> String {
            rs.iter()
                .map(|r| format!("({r})"))
                .collect::<Vec<_>>()
                .join(",")
        };
        let bars = dir.join("b.parquet").to_string_lossy().to_string();
        let dec = dir.join("d.parquet").to_string_lossy().to_string();
        let con = duckdb::Connection::open(":memory:").unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v\
                 (ts_code, time, open, high, low, close, vol, amount)) \
                 TO '{}' (FORMAT PARQUET)",
                rows(bars_rows),
                bars.replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v(ts_code, time, action, qty)) \
                 TO '{}' (FORMAT PARQUET)",
                rows(dec_rows),
                dec.replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        let xdir = dir.join("xdxr");
        std::fs::create_dir_all(&xdir).unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v(ts_code, ex_date, category, \
                 div_per_share, send_per_share, pei_per_share, pei_price)) \
                 TO '{}' (FORMAT PARQUET)",
                rows(xdxr_rows),
                xdir.join("2024.parquet")
                    .to_string_lossy()
                    .replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        (
            bars,
            dec,
            xdir.to_string_lossy().to_string(),
            dir.to_string_lossy().to_string(),
        )
    }

    /// 除权除息 ①：10 送 10 —— 股数翻倍、成本减半，除权日「持仓市值 + 现金」连续；
    /// 除权后卖出的是**新股数**（漏做会计层只会卖 1000 股 = 凭空腰斩）
    #[test]
    fn xdxr_song_zhuan_doubles_shares_and_keeps_equity_continuous() {
        // 01-02 买入 1000 股 @20；01-03 除权日（10 送 10 → 参考价 = 20/2 = 10.00）；
        // 01-04 全部卖出（成交价 10.2）
        let bars = [
            "'000001.SZ','2024-01-01',20.0,20.0,20.0,20.0,1000.0,20000.0",
            "'000001.SZ','2024-01-02',20.0,20.0,20.0,20.0,1000.0,20000.0",
            "'000001.SZ','2024-01-03',10.0,10.0,10.0,10.0,1000.0,10000.0",
            "'000001.SZ','2024-01-04',10.2,10.2,10.2,10.2,1000.0,10200.0",
        ];
        let dec = [
            "'000001.SZ','2024-01-01','buy',1000",
            "'000001.SZ','2024-01-03','sell',NULL",
        ];
        let xd = ["'000001.SZ','20240103',1,0.0,1.0,0.0,0.0"];
        let (b, d, xdir, dir) = fixture_ca(&bars, &dec, &xd);
        let sdir = std::path::Path::new(&dir).join("state");
        let cfg = Cfg {
            xdxr: Some(xdir),
            emit_state: Some(sdir.to_string_lossy().replace('\\', "/")),
            ..F
        };
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(&store, None, &cfg).expect("run");

        assert!(s.rejects.is_empty(), "不应有拒单: {:?}", s.rejects);
        assert_eq!(s.trades.len(), 2);
        assert_eq!(s.trades[0].qty, 1000, "买入 1000 股");
        let sell = &s.trades[1];
        assert_eq!(sell.time, "2024-01-04");
        // ★ 核心：除权后持仓 2000 股，卖出的就是 2000 股
        assert_eq!(sell.qty, 2000, "10 送 10 → 1000 股变 2000 股");
        // 成交价仍取除权后的**真实价**（10.2），不做任何复权折算
        let eff = sim_core::fmt::round_n(10.2 * (1.0 - 1.0 / 10_000.0), 4);
        assert!((sell.price - eff).abs() < 1e-9, "成交价 {}", sell.price);
        // 盈亏独立手算（不复用被测逻辑）：成本 = 1000 股买入全成本（送转后总额不变），
        // 卖出 2000 股按 10.2 → 只赚"10.2 vs 除权参考价 10.0"这段真实涨幅
        let eff_buy = 20.0 * (1.0 + 1.0 / 10_000.0);
        let gross_buy: f64 = eff_buy * 1000.0;
        let cost_basis = gross_buy + f64::max(gross_buy * 0.00025, 5.0);
        let gross_sell: f64 = 10.2 * (1.0 - 1.0 / 10_000.0) * 2000.0;
        let fee_sell = f64::max(gross_sell * 0.00025, 5.0) + gross_sell * 0.0005;
        let exp_pnl = gross_sell - fee_sell - cost_basis;
        let pnl = sell.pnl.unwrap();
        assert!((pnl - exp_pnl).abs() < 0.05, "盈亏 {pnl} vs 手算 {exp_pnl}");
        assert!(
            pnl > -100.0,
            "除权前后应只差费用与真实涨幅（{pnl}）—— 漏做会计层会凭空亏 ~50%"
        );

        // 连续性断言：除权日「持仓市值 + 现金」连续（容差 = 新股数 × 0.005）
        let (_, cash_pre, eq_pre) = s.equity[1]; // 01-02：除权前，1000 股 × 20.0
        let (_, cash_ex, eq_ex) = s.equity[2]; // 01-03：除权日，2000 股 × 10.0（= 参考价）
        assert_eq!(
            cash_pre.to_bits(),
            cash_ex.to_bits(),
            "无分红则除权日现金不变"
        );
        let tol = 2000.0 * 0.005;
        assert!(
            (eq_ex - eq_pre).abs() <= tol,
            "除权日权益须连续：{eq_pre} → {eq_ex}（容差 新股数×0.005 = {tol}）"
        );

        // 可观测账
        assert_eq!(s.ca.events_loaded, 1);
        assert_eq!(s.ca.applied, 1, "对持仓实际应用 1 次");
        assert_eq!(s.ca.send_shares, 1000.0, "送转新增 1000 股");
        assert_eq!(s.ca.dividends, 0.0);

        // 状态三件套：positions 的 entry_price 也必须摊薄（否则策略侧 close/entry 比值失真）
        let con = duckdb::Connection::open(":memory:").unwrap();
        let pos: Vec<(String, i64, f64)> = {
            let mut st = con
                .prepare(&format!(
                    "SELECT date, qty, entry_price FROM read_parquet('{}/positions.parquet') \
                     ORDER BY date",
                    sdir.to_string_lossy().replace('\\', "/")
                ))
                .unwrap();
            st.query_map([], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)))
                .unwrap()
                .flatten()
                .collect()
        };
        assert_eq!(
            pos.len(),
            2,
            "01-02 / 01-03 两个持仓日（01-04 已清仓）: {pos:?}"
        );
        assert_eq!(pos[0].1, 1000);
        assert_eq!(pos[1].0, "2024-01-03");
        assert_eq!(pos[1].1, 2000, "除权日起持仓行股数翻倍");
        assert!(
            (pos[1].2 - pos[0].2 / 2.0).abs() < 1e-9,
            "entry_price 须随送转摊薄（{} → {}）",
            pos[0].2,
            pos[1].2
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 除权除息 ②：现金分红 —— 股数不变、现金按**除权前股数**增加；除权日权益连续
    #[test]
    fn xdxr_cash_dividend_credits_cash_only() {
        // 每股派 0.5 → 除权参考价 = 20 − 0.5 = 19.50
        let bars = [
            "'000001.SZ','2024-01-01',20.0,20.0,20.0,20.0,1000.0,20000.0",
            "'000001.SZ','2024-01-02',20.0,20.0,20.0,20.0,1000.0,20000.0",
            "'000001.SZ','2024-01-03',19.5,19.5,19.5,19.5,1000.0,19500.0",
            "'000001.SZ','2024-01-04',19.6,19.6,19.6,19.6,1000.0,19600.0",
        ];
        let dec = [
            "'000001.SZ','2024-01-01','buy',1000",
            "'000001.SZ','2024-01-03','sell',NULL",
        ];
        let xd = ["'000001.SZ','20240103',1,0.5,0.0,0.0,0.0"];
        let (b, d, xdir, dir) = fixture_ca(&bars, &dec, &xd);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(
            &store,
            None,
            &Cfg {
                xdxr: Some(xdir.clone()),
                ..F
            },
        )
        .expect("run");
        assert!(s.rejects.is_empty(), "不应有拒单: {:?}", s.rejects);
        // 股数不变（分红不改变股数）：卖出仍为 1000 股
        assert_eq!(s.trades[1].qty, 1000, "现金分红不改股数");
        // 现金增加 = 除权前股数 × 每股分红 = 1000 × 0.5
        assert_eq!(s.ca.dividends, 500.0);
        assert_eq!(s.ca.applied, 1);
        assert_eq!(s.ca.send_shares, 0.0);
        // 连续性：除权日权益与除权前一致（容差 = 新股数 × 0.005，此处股数不变）
        let (cash_pre, eq_pre) = (s.equity[1].1, s.equity[1].2);
        let (cash_ex, eq_ex) = (s.equity[2].1, s.equity[2].2);
        assert!(
            (cash_ex - (cash_pre + 500.0)).abs() < 1e-9,
            "除权日现金 = 除权前现金 + 500（{cash_pre} → {cash_ex}）"
        );
        let tol = 1000.0 * 0.005;
        assert!(
            (eq_ex - eq_pre).abs() <= tol,
            "除权日权益须连续：{eq_pre} → {eq_ex}（容差 {tol}）"
        );

        // 与"不启用事件表"的同一回测对拍：期末现金恰好多 500（分红是唯一差异）
        let s0 = run(&store, None, &F).expect("run");
        assert!(s0.ca.applied == 0, "无事件表 → 零应用");
        assert!(
            ((s.cash_final - s0.cash_final) - 500.0).abs() < 1e-9,
            "期末现金差 {} 应为 500",
            s.cash_final - s0.cash_final
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 除权除息 ③：配股 —— 现金充足则按除权前股数认购；不足则**整笔放弃**（两种都断言）
    #[test]
    fn xdxr_pei_applied_when_affordable_and_skipped_when_not() {
        // 每股配 0.3 股、配股价 5 元 → 参考价 = (20 + 5×0.3) / 1.3 = 16.5385 → 16.54
        let bars = [
            "'000001.SZ','2024-01-01',20.0,20.0,20.0,20.0,1000.0,20000.0",
            "'000001.SZ','2024-01-02',20.0,20.0,20.0,20.0,1000.0,20000.0",
            "'000001.SZ','2024-01-03',16.54,16.54,16.54,16.54,1000.0,16540.0",
            "'000001.SZ','2024-01-04',16.6,16.6,16.6,16.6,1000.0,16600.0",
        ];
        let dec = [
            "'000001.SZ','2024-01-01','buy',1000",
            "'000001.SZ','2024-01-03','sell',NULL",
        ];
        let xd = ["'000001.SZ','20240103',1,0.0,0.0,0.3,5.0"];
        let (b, d, xdir, dir) = fixture_ca(&bars, &dec, &xd);
        let store = Store::open_ex(&b, &d, None).expect("open");

        // (a) 现金充足（10 万本金买 1000 股后剩 ~98 万 ≥ 需 1500）→ 参与
        let s = run(
            &store,
            None,
            &Cfg {
                xdxr: Some(xdir.clone()),
                ..F
            },
        )
        .expect("run");
        assert!(s.rejects.is_empty(), "不应有拒单: {:?}", s.rejects);
        assert_eq!(s.ca.pei_applied, 1, "应参与配股");
        assert_eq!(s.ca.pei_skipped, 0);
        assert_eq!(s.ca.pei_shares, 300.0, "认购 1000 × 0.3 股");
        assert_eq!(s.ca.pei_cash, 1500.0, "支出 300 × 5 元");
        assert_eq!(s.trades[1].qty, 1300, "配股后持仓 1300 股，卖出即 1300 股");
        assert_eq!(s.ca.send_shares, 0.0, "无送转");
        let (cash_pre, eq_pre) = (s.equity[1].1, s.equity[1].2);
        let (cash_ex, eq_ex) = (s.equity[2].1, s.equity[2].2);
        assert!(
            (cash_ex - (cash_pre - 1500.0)).abs() < 1e-9,
            "除权日现金 = 除权前 − 1500（{cash_pre} → {cash_ex}）"
        );
        // 连续性容差 = 新股数 × 0.005 = 6.5 元（参考价 16.5385 → 16.54 的取整误差 ×1300 ≈ 2 元）
        let tol = 1300.0 * 0.005;
        assert!(
            (eq_ex - eq_pre).abs() <= tol,
            "配股后权益须连续：{eq_pre} → {eq_ex}（容差 {tol}）"
        );

        // (b) 现金不足（本金 2.4 万买 1000 股后剩 ~4000 < 需 1000×1.0×5 = 5000）→ 放弃
        //     每股配 1 股、配股价 5 元 → 参考价 = (20 + 5) / 2 = 12.50
        let bars2 = [
            "'000001.SZ','2024-01-01',20.0,20.0,20.0,20.0,1000.0,20000.0",
            "'000001.SZ','2024-01-02',20.0,20.0,20.0,20.0,1000.0,20000.0",
            "'000001.SZ','2024-01-03',12.5,12.5,12.5,12.5,1000.0,12500.0",
            "'000001.SZ','2024-01-04',12.6,12.6,12.6,12.6,1000.0,12600.0",
        ];
        let xd2 = ["'000001.SZ','20240103',1,0.0,0.0,1.0,5.0"];
        let (b2, d2, xdir2, dir2) = fixture_ca(&bars2, &dec, &xd2);
        let store2 = Store::open_ex(&b2, &d2, None).expect("open");
        let cfg2 = Cfg {
            capital: 24_000.0,
            xdxr: Some(xdir2),
            ..F
        };
        let s2 = run(&store2, None, &cfg2).expect("run");
        assert!(s2.rejects.is_empty(), "不应有拒单: {:?}", s2.rejects);
        assert_eq!(s2.ca.pei_skipped, 1, "现金不足 → 放弃配股并计数");
        assert_eq!(s2.ca.pei_applied, 0);
        assert_eq!(s2.ca.pei_shares, 0.0);
        assert_eq!(s2.trades[1].qty, 1000, "放弃配股 → 股数不变");
        assert_eq!(
            s2.equity[2].1.to_bits(),
            s2.equity[1].1.to_bits(),
            "放弃配股不动现金"
        );
        // 放弃配股 = 被稀释的**真实**亏损（参考价 12.5 vs 前收 20，而股数没变）——
        // 这是会计层要如实反映的经济事实，不是"凭空跳空"
        let lost = s2.equity[1].2 - s2.equity[2].2;
        assert!(
            (lost - 1000.0 * 7.5).abs() <= 1000.0 * 0.005,
            "放弃配股的稀释损失 ≈ 1000 × (20 − 12.5)，实际 {lost}"
        );
        // 与不用事件表的同回测对拍：放弃配股是**严格无操作**（逐位一致）
        let s2b = run(&store2, None, &cfg2_without(&cfg2)).expect("run");
        assert_eq!(
            s2.cash_final.to_bits(),
            s2b.cash_final.to_bits(),
            "放弃配股：现金逐位不变"
        );
        assert_eq!(s2.trades[1].qty, s2b.trades[1].qty);
        let _ = std::fs::remove_dir_all(&dir);
        let _ = std::fs::remove_dir_all(&dir2);
    }

    /// 同上但关掉事件表（`--no-xdxr` 语义）：配股放弃路径的逐位对照用
    fn cfg2_without(cfg: &Cfg) -> Cfg {
        Cfg {
            xdxr: None,
            emit_state: None,
            ..cfg.clone()
        }
    }

    /// 除权除息 ④（核心）：除权日**当天**成交 —— 用除权后的股数与除权后的真实价；
    /// 漏做会计层会凭空亏损（同 fixture 关掉事件表即可复现 → 本用例必须能失败）
    #[test]
    fn xdxr_ex_date_fill_uses_post_ex_shares_and_price() {
        // 01-02 买入 1000 股 @20；01-03 除权日 10 送 10（参考价 10.00）；01-02 的卖单在
        // 除权日开盘成交（成交价 10.0 = 除权后真实价，股数 = 除权后 2000 股）
        let bars = [
            "'000001.SZ','2024-01-01',20.0,20.0,20.0,20.0,1000.0,20000.0",
            "'000001.SZ','2024-01-02',20.0,20.0,20.0,20.0,1000.0,20000.0",
            "'000001.SZ','2024-01-03',10.0,10.0,10.0,10.0,1000.0,10000.0",
            "'000001.SZ','2024-01-04',10.1,10.1,10.1,10.1,1000.0,10100.0",
            "'000001.SZ','2024-01-05',10.2,10.2,10.2,10.2,1000.0,10200.0",
        ];
        let dec = [
            "'000001.SZ','2024-01-01','buy',1000",
            "'000001.SZ','2024-01-02','sell',NULL",
        ];
        let xd = ["'000001.SZ','20240103',1,0.0,1.0,0.0,0.0"];
        let (b, d, xdir, dir) = fixture_ca(&bars, &dec, &xd);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(
            &store,
            None,
            &Cfg {
                xdxr: Some(xdir),
                ..F
            },
        )
        .expect("run");

        assert!(
            s.rejects.is_empty(),
            "除权日不应被判跌停（涨跌停基准用除权参考价 10.00 = 前收 20/2）: {:?}",
            s.rejects
        );
        let sell = s.trades.iter().find(|t| t.side == "sell").unwrap();
        assert_eq!(
            sell.time, "2024-01-03",
            "除权日当天成交（未被误判跌停顺延）"
        );
        assert_eq!(sell.defers, 0);
        // 成交价 = 除权后的真实价（bar 的 10.0），股数 = 除权后的 2000 股
        let eff = sim_core::fmt::round_n(10.0 * (1.0 - 1.0 / 10_000.0), 4);
        assert!((sell.price - eff).abs() < 1e-9, "成交价 {}", sell.price);
        assert_eq!(sell.qty, 2000, "除权日成交须用除权后股数");
        let pnl = sell.pnl.unwrap();
        assert!(pnl.abs() < 100.0, "除权日了结应≈打平（仅费用），实际 {pnl}");

        // 反例（证明本用例能失败）：同一 fixture 关掉事件表 → 除权日被误判跌停（前收 20
        // vs 除权价 10 = −50%），顺延到次日才成交，且只卖得出 1000 股 → 凭空亏 1 万级
        //（真实价腰斩而股数没变 = 复权口径改造前的老 bug）
        let s0 = run(&store, None, &F).expect("run");
        let sell0 = s0.trades.iter().find(|t| t.side == "sell").unwrap();
        assert_eq!(
            sell0.time, "2024-01-04",
            "漏做会计层 → 除权日被误判跌停、顺延一天"
        );
        assert_eq!(sell0.qty, 1000, "漏做会计层 → 只卖 1000 股");
        assert!(
            sell0.pnl.unwrap() < -9_000.0,
            "漏做会计层 → 凭空亏损 {:?}（本用例必须能失败）",
            sell0.pnl
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 除权除息 ⑤：除权日在**最后一笔成交之后** —— 收尾兜底仍要派息/调股数；
    /// `ex_date > 区间末` 的**未来事件**（已公告未实施）必须剔除
    #[test]
    fn xdxr_after_last_fill_applied_and_future_events_dropped() {
        // 01-02 买入后再无成交；01-04 除权（每股派 0.5 → 参考价 19.5）；
        // 另有一条 2026 年的未来事件（已公告未实施）——区间末为 2024-01-05，不得生效
        let bars = [
            "'000001.SZ','2024-01-01',20.0,20.0,20.0,20.0,1000.0,20000.0",
            "'000001.SZ','2024-01-02',20.0,20.0,20.0,20.0,1000.0,20000.0",
            "'000001.SZ','2024-01-03',20.0,20.0,20.0,20.0,1000.0,20000.0",
            "'000001.SZ','2024-01-04',19.5,19.5,19.5,19.5,1000.0,19500.0",
            "'000001.SZ','2024-01-05',19.6,19.6,19.6,19.6,1000.0,19600.0",
        ];
        let dec = ["'000001.SZ','2024-01-01','buy',1000"];
        let xd = [
            "'000001.SZ','20240104',1,0.5,0.0,0.0,0.0",
            "'000001.SZ','20260101',1,9.9,9.9,0.0,0.0",
        ];
        let (b, d, xdir, dir) = fixture_ca(&bars, &dec, &xd);
        let store = Store::open_ex(&b, &d, None).expect("open");
        let s = run(
            &store,
            None,
            &Cfg {
                xdxr: Some(xdir),
                ..F
            },
        )
        .expect("run");
        assert_eq!(s.ca.events_loaded, 2, "两条事件都装进来了（标的在决策里）");
        assert_eq!(s.ca.applied, 1, "只应用区间内的 1 条；未来事件被剔除");
        assert_eq!(s.ca.dividends, 500.0, "收尾兜底仍派息");
        // 期末现金 = 买入后现金 + 500（持仓未卖，现金只多这笔分红）
        let cash_after_buy = s.equity[1].1;
        assert!(
            (s.cash_final - (cash_after_buy + 500.0)).abs() < 1e-9,
            "期末现金 {} 应含最后一笔成交之后的除权派息",
            s.cash_final
        );
        // 除权日权益连续（容差 = 新股数 × 0.005）
        let (eq_pre, eq_ex) = (s.equity[2].2, s.equity[3].2);
        assert!(
            (eq_ex - eq_pre).abs() <= 1000.0 * 0.005,
            "除权日权益须连续：{eq_pre} → {eq_ex}"
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 兼容性硬指标：事件表**缺失**或**该股无事件** → 与改造前逐位一致（to_bits 对拍）
    #[test]
    fn no_xdxr_events_is_bitwise_identical() {
        let bars = [
            "'000001.SZ','2024-01-02',10.0,10.6,9.9,10.5,1000.0,10000.0",
            "'000001.SZ','2024-01-03',11.0,11.3,10.9,11.2,1000.0,11000.0",
            "'000001.SZ','2024-01-04',12.0,12.6,11.9,12.5,1000.0,12000.0",
        ];
        let dec = [
            "'000001.SZ','2024-01-02','buy',1000",
            "'000001.SZ','2024-01-03','sell',NULL",
        ];
        // 事件表里只有**别的标的**的事件（本回测不持有 → 会计层无从生效）
        let xd = ["'999999.SZ','20240103',1,1.0,1.0,0.0,0.0"];
        let (b, d, xdir, dir) = fixture_ca(&bars, &dec, &xd);
        let store = Store::open_ex(&b, &d, None).expect("open");

        // A 关表 / B 表路径不存在（静默降级）/ C 表在但该股无事件
        let sa = run(&store, None, &F).expect("run");
        let sb = run(
            &store,
            None,
            &Cfg {
                xdxr: Some(format!("{dir}/no_such_dir")),
                ..F
            },
        )
        .expect("run（缺失事件表须静默降级）");
        let sc = run(
            &store,
            None,
            &Cfg {
                xdxr: Some(xdir),
                ..F
            },
        )
        .expect("run");

        for (tag, s) in [("缺失", &sb), ("无事件", &sc)] {
            assert_eq!(s.ca.events_loaded, 0, "{tag}：装载 0 条事件");
            assert_eq!(s.ca.applied, 0, "{tag}：应用 0 次");
            assert_eq!(s.trades.len(), sa.trades.len(), "{tag}：成交笔数");
            for (x, y) in sa.trades.iter().zip(s.trades.iter()) {
                assert_eq!(x.time, y.time);
                assert_eq!(x.side, y.side);
                assert_eq!(x.qty, y.qty);
                assert_eq!(x.price.to_bits(), y.price.to_bits(), "{tag}：成交价逐位");
                assert_eq!(x.gross.to_bits(), y.gross.to_bits(), "{tag}：成交金额逐位");
                assert_eq!(x.fee.to_bits(), y.fee.to_bits(), "{tag}：费用逐位");
                assert_eq!(
                    x.pnl.map(f64::to_bits),
                    y.pnl.map(f64::to_bits),
                    "{tag}：盈亏逐位"
                );
                assert_eq!(x.defers, y.defers);
            }
            assert_eq!(s.rejects.len(), sa.rejects.len(), "{tag}：拒单数");
            assert_eq!(
                s.cash_final.to_bits(),
                sa.cash_final.to_bits(),
                "{tag}：期末现金逐位"
            );
            assert_eq!(
                s.pf_fees.to_bits(),
                sa.pf_fees.to_bits(),
                "{tag}：总费用逐位"
            );
            assert_eq!(s.equity.len(), sa.equity.len(), "{tag}：权益点数");
            for ((d1, c1, e1), (d2, c2, e2)) in sa.equity.iter().zip(s.equity.iter()) {
                assert_eq!(d1, d2, "{tag}：权益横轴日期");
                assert_eq!(c1.to_bits(), c2.to_bits(), "{tag}：日现金逐位");
                assert_eq!(e1.to_bits(), e2.to_bits(), "{tag}：日权益逐位");
            }
        }
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 决策带 **`weight` 列**（契约 v6 / P4）的夹具。
    fn fixture_w(bars_rows: &[&str], dec_rows: &[&str]) -> (String, String, String) {
        let n = SEQ.fetch_add(1, Ordering::SeqCst);
        let dir = std::env::temp_dir().join(format!("strategy_rs_w{}_{}", std::process::id(), n));
        std::fs::create_dir_all(&dir).unwrap();
        let rows = |rs: &[&str]| -> String {
            rs.iter()
                .map(|r| format!("({r})"))
                .collect::<Vec<_>>()
                .join(",")
        };
        let bars = dir.join("b.parquet").to_string_lossy().to_string();
        let dec = dir.join("d.parquet").to_string_lossy().to_string();
        let con = duckdb::Connection::open(":memory:").unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v(ts_code, time, open, high, low, close, vol, amount)) TO '{}' (FORMAT PARQUET)",
                rows(bars_rows),
                bars.replace("'", "''")
            ),
            [],
        )
        .unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v2(ts_code, time, action, weight)) TO '{}' (FORMAT PARQUET)",
                rows(dec_rows),
                dec.replace("'", "''")
            ),
            [],
        )
        .unwrap();
        (bars, dec, dir.to_string_lossy().to_string())
    }

    /// **DEF-20261026-20 判据（A 股侧，端到端能变红）**：decisions 带契约外列（`stop_loss`）
    /// ⇒ `run()` 必须 `bad_args` **点名该列**；同一条决策**去掉该列**后必须照常跑出结果
    /// （证明不是"一刀切拒绝所有决策文件"）。
    ///
    /// 修前实测（缺陷单 §2）：把 `sl` 从 0.15 改 0.01 再改 0，三段读数**逐位相同** ——
    /// 那一列全链路无人读、也不报错 ⇒ 策略作者以为设了止损，实际没有。
    ///
    /// **能变红**：删掉 `engine::run` 开头那句 `check_decision_contract_columns` ⇒ 本用例红。
    #[test]
    fn unknown_decision_column_is_rejected_and_named() {
        let bars = [
            "'000001.SZ','2026-01-05 00:00:00',10.0,10.5,9.8,10.0,1000.0,10000.0",
            "'000001.SZ','2026-01-06 00:00:00',10.0,10.5,9.8,10.2,1000.0,10000.0",
        ];
        // ① 带契约外列 ⇒ bad_args 点名
        let dir = std::env::temp_dir().join(format!("strategy_rs_stoploss_{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let con = duckdb::Connection::open(":memory:").unwrap();
        let b = dir.join("b.parquet").to_string_lossy().to_string();
        let d = dir.join("d.parquet").to_string_lossy().to_string();
        let rows = |rs: &[&str]| -> String {
            rs.iter()
                .map(|r| format!("({r})"))
                .collect::<Vec<_>>()
                .join(",")
        };
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v(ts_code, time, open, high, low, close, vol, amount)) \
                 TO '{}' (FORMAT PARQUET)",
                rows(&bars),
                b.replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v(ts_code, time, action, stop_loss)) \
                 TO '{}' (FORMAT PARQUET)",
                rows(&["'000001.SZ','2026-01-05 00:00:00','buy',0.15"]),
                d.replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        let store = Store::open_ex(&b, &d, None).expect("open（列校验在 run 里）");
        let e = run(&store, None, &F).expect_err("契约外列必须拒跑");
        assert!(e.starts_with("bad_args:"), "{e}");
        assert!(e.contains("stop_loss"), "文案必须点名该列：{e}");
        // 契约 v10（2026-11-25）改了文案：止损落点从"manage()/信号 SQL"变成
        // **契约价位列 `stop_px`/`tp_px`**（加密域）与订单列；A 股引擎共用同一句文案。
        assert!(
            e.contains("stop_px") && e.contains("order_type"),
            "文案必须告诉调用侧止损该写在哪（契约价位列/订单列）：{e}"
        );

        // ② 契约列集合 ⇒ 照常成交（反向用例）
        let dec_ok = dir.join("d_ok.parquet").to_string_lossy().to_string();
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES {}) AS v(ts_code, time, action, qty)) \
                 TO '{}' (FORMAT PARQUET)",
                rows(&["'000001.SZ','2026-01-05 00:00:00','buy',100"]),
                dec_ok.replace('\'', "''")
            ),
            [],
        )
        .unwrap();
        let store = Store::open_ex(&b, &dec_ok, None).expect("open");
        let s = run(&store, None, &F).expect("契约列必须照常跑");
        assert_eq!(s.trades.len(), 1, "应恰好 1 笔成交：{:?}", s.trades);
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// **P4 判据**：`weight` 协议给出**等权组合**（不再几何递减），且非法权重被拒。
    ///
    /// 对照（`strategy-dev` 铁律 9 既有实测）：用 `size_fraction=0.95` 逐笔顺序扣减时，
    /// 8 只组合 top1 权重 0.80（约等于单资产）、结果对 `prio` 从 -12% 摆到 +107%。
    /// 这里 5 只各 `weight=0.2` ⇒ 每只成交金额都应约等于权益的 20%。
    #[test]
    fn weight_protocol_gives_equal_weights_and_rejects_bad() {
        let codes = [
            "000001.SZ",
            "000002.SZ",
            "000003.SZ",
            "000004.SZ",
            "000005.SZ",
        ];
        let mut bars: Vec<String> = Vec::new();
        for c in codes {
            bars.push(format!(
                "'{c}','2024-01-02',10.0,10.6,9.9,10.0,1000.0,10000.0"
            ));
            bars.push(format!(
                "'{c}','2024-01-03',10.0,10.6,9.9,10.0,1000.0,10000.0"
            ));
        }
        let br: Vec<&str> = bars.iter().map(String::as_str).collect();
        let dec = [
            "'000001.SZ','2024-01-02','buy',0.2",
            "'000002.SZ','2024-01-02','buy',0.2",
            "'000003.SZ','2024-01-02','buy',0.2",
            "'000004.SZ','2024-01-02','buy',0.2",
            "'000005.SZ','2024-01-02','buy',0.2",
        ];
        let (b, dpath, dir) = fixture_w(&br, &dec);
        let s = run(&Store::open_ex(&b, &dpath, None).expect("open"), None, &F).expect("run");
        assert_eq!(s.trades.len(), 5, "{:?}", s.rejects);
        let eq = F.capital;
        for t in &s.trades {
            let w = t.gross / eq;
            assert!(
                (w - 0.2).abs() < 0.02,
                "{} 权重 {w:.4} 偏离 0.2（几何递减回来了？）",
                t.ts_code
            );
        }
        let total: f64 = s.trades.iter().map(|t| t.gross).sum();
        assert!(total > eq * 0.95, "总投入 {total:.0} 应接近权益 {eq:.0}");

        // 负例：weight 越界 ⇒ 拒单（不静默按 0.95 兜底）
        let dec_bad = ["'000001.SZ','2024-01-02','buy',1.5"];
        let (b2, d2, dir2) = fixture_w(&br, &dec_bad);
        let s2 = run(&Store::open_ex(&b2, &d2, None).expect("open"), None, &F).expect("run");
        assert_eq!(s2.trades.len(), 0);
        assert_eq!(s2.rejects.len(), 1);
        assert!(
            s2.rejects[0].reason.contains("weight 非法"),
            "{}",
            s2.rejects[0].reason
        );

        let _ = std::fs::remove_dir_all(&dir);
        let _ = std::fs::remove_dir_all(&dir2);
    }

    /// **P6 判据**：`--as-of` 截断 + 挂单跨日。
    ///
    /// 场景：决策在 `2024-01-02`，`--as-of` 也到 `01-02` ⇒ **当日没有可成交的 bar**
    /// （`next_open` 要 T+1）⇒ 必须写进挂单；次日 `--as-of 01-03` 读回挂单 ⇒ 成交 1 笔。
    /// 这条不成立，"逐日推进"就必然丢单（2026-10-19 实测：35 笔基准只跑出 22 笔）。
    #[test]
    fn as_of_truncates_bars_and_pending_carries_over() {
        let bars = [
            "'600000.SH','2024-01-02',10.0,10.6,9.9,10.0,1000.0,10000.0",
            "'600000.SH','2024-01-03',10.0,10.6,9.9,10.2,1000.0,10000.0",
            "'600000.SH','2024-01-04',10.2,10.8,10.0,10.5,1000.0,10000.0",
        ];
        let (b, dpath, dir) = fixture_qty(&bars, &["'600000.SH','2024-01-02','buy',1000"]);
        let pend = format!("{dir}/pending.json");

        // ① as_of = 决策当天 ⇒ 无候选 bar ⇒ 0 成交 + 写出挂单
        let cfg1 = Cfg {
            as_of: Some("2024-01-02".into()),
            pending_in: Some(pend.clone()),
            pending_out: Some(pend.clone()),
            ..F
        };
        let s1 = run(
            &Store::open_ex(&b, &dpath, None).expect("open"),
            None,
            &cfg1,
        )
        .expect("run1");
        assert_eq!(s1.trades.len(), 0, "as_of 截断到决策当天，不该有成交");
        let txt = std::fs::read_to_string(&pend).expect("挂单文件应被写出");
        assert!(txt.contains("600000.SH"), "挂单里应有该决策：{txt}");

        // ② as_of = 次日 ⇒ 读回挂单 ⇒ 成交 1 笔
        //    ⚠️ 次日用的决策文件里**不能有那条旧决策**（逐日推进时每天是当天切片）——
        //    否则旧决策 + 挂单是同一笔，会被撮合两次（本条测试的第一次实现就栽在这）。
        let (b2, d2, dir2) = fixture_qty(&bars, &["'600000.SH','2024-01-03','hold',0"]);
        let cfg2 = Cfg {
            as_of: Some("2024-01-03".into()),
            pending_in: Some(pend.clone()),
            pending_out: Some(pend),
            ..F
        };
        let s2 = run(&Store::open_ex(&b2, &d2, None).expect("open"), None, &cfg2).expect("run2");
        assert_eq!(s2.trades.len(), 1, "{:?}", s2.rejects);
        assert_eq!(s2.trades[0].ts_code, "600000.SH");

        let _ = std::fs::remove_dir_all(&dir);
        let _ = std::fs::remove_dir_all(&dir2);
    }
}
