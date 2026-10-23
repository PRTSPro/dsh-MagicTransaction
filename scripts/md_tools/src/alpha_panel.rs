//! S5 面板装配 —— 从 DuckLake **只读**装配因子引擎需要的宽矩阵。
//!
//! 这一层的职责：把"库里有什么"翻译成"算子核要什么"（`Grid` 标的为主序 + NaN 表缺失），
//! 并守住三件事：**universe 的时点语义**、**池水位守门**、**不可交易样本不得变成可交易**。
//!
//! ## 两条本仓实测定论（不照抄参考仓的地方，都有实测依据）
//!
//! **R1：单位（2026-10-08 全市场实测）** —— 本仓 `biz.day_adj` 的 **`vol` 单位是股、`amount` 单位是元**：
//! `amount/vol` 与**原始价**（`close/adj_factor`）在 2026-09-30 全市场的中位相对偏离 **0.54%**，
//! 而参考仓 `base.vwap(equity_cn)` 的 `amount*1000/(vol*100+1)` 偏离 **902.7%**（正好 10×，
//! 因为它假设的是 tushare 的「手 / 千元」）。
//! ⇒ **本仓 `vwap = amount / vol`**，绝不照抄参考仓公式；该差异已在 `alpha/LICENSE-NOTICE.md` 登记。
//!
//! **R6：池水位字段（2026-10-08 实测）** —— `pool.pools.updated_at` 才是水位
//! （`all_listed` = 2026-09-30 16:13，与事实层末日同日；`csi300_pit` = 2026-10-03）。
//! **不是** `max(pool_members.valid_from)`（那是"最近一只新股上市日"，实测 2026-09-11，
//! 天然落后 —— 之前据此判"池落后 19 天"是**误读**）。
//!
//! ## 未建模（必须回显在产物 `unmodeled` 里）
//! 精确涨跌幅（10/20/20/30% 四种板块规则 + 新股前 5 日不设限）、ST 状态（无 PIT 名单，
//! 用当前名剔除会前视）、行业/市值中性、交易成本、T+0 日内卖出（**T+1 卖出约束在评估口径下自动满足**，
//! 见 `UNMODELED` 里的说明）、流通市值。
use crate::alpha_ops::Grid;
use duckdb::Connection;
use serde_json::{Value, json};
use std::collections::BTreeMap;

pub const DEFAULT_POOL: &str = "all_listed";
pub const DEFAULT_START: &str = "2016-01-01";
pub const DEFAULT_MIN_LISTED_DAYS: i64 = 60;
/// 池水位落后事实层超过这个**交易日**数就拒跑（不是静默截断；R-04 起按交易日计）
pub const DEFAULT_WATERMARK_TOLERANCE_DAYS: i64 = 5;

/// 内存估算模型（R-05 实测标定）：固定开销 + 每格开销。
/// 实测两点（`alpha panel` 2016-01-04~2024-03-29）：4.01M 格 → 1672 MB；11.70M 格 → 2579 MB。
pub const MEM_EST_FIXED_GB: f64 = 1.2;
pub const MEM_EST_B_PER_CELL: f64 = 118.0;
/// 仓规：脚本级资源上限 4GB（见 AGENTS.md 硬约束 8）
pub const MEM_LIMIT_GB: f64 = 4.0;

pub const UNMODELED: &[&str] = &[
    "精确涨跌幅限制（10/20/20/30% 板块规则 + 新股前 5 日不设限）—— 仅用「停牌 + 一字板」近似",
    "ST 状态（无 PIT 名单；按当前名剔除会前视，故不剔除）",
    "行业中性 / 市值中性（本仓无行业分类表）",
    "交易成本与冲击",
    // R-12（2026-10-08）：原写「未建模：T+1 卖出约束」**是错的** —— 评估口径下它自动满足：
    // 入场 = T+1 开盘，出场 = T+1+H 开盘（H≥1 ⇒ 最早 T+2 开盘），A 股 T+1（当日买入次日才可卖）
    // 在任何被评估的 H 上都成立。真正没有建模的是 **T+0 日内卖出**，而本系统不产生 T+0 出场。
    "T+1 卖出约束（**评估口径下自动满足**：T+1 开盘入场、T+1+H 开盘出场，H≥1 ⇒ 最早 T+2 卖出；\
     未建模的是 T+0 日内卖出，而本系统不产生 T+0 出场）",
    "流通市值（本仓只有总股本 total_share）",
    // 🔴 C-01（2026-10-18 数据层审查 · 修复包 D）：这一条**不是"未建模"**，而是**必须与结论
    // 一起读的行集口径**。放进这张表是因为它是唯一会进每一份 alpha 报告的通道
    // （`alpha.rs` 的报告生成直接回显 `UNMODELED`）—— 口径差不能只活在代码注释里。
    "**行集口径（与库内指标不同源）**：日频面板**保留** `vol=0` 停牌占位 bar\
     （`o=h=l=c=前收`、`amount=0`；窗口内被当成一个平盘观测），而库内指标 `build-ind`\
     **已剔除**它们（`ind.rs` 的 `vol > 0`）⇒ 同名均线/波动率在「库里」与「面板」上是两条线。\
     两侧语义**天然不等价**（面板=日期轴，剔行会把其后 n-1 天变 NaN），裁决见\
     `工作区\\数据系统深度审查_20261013\\待拍板事项_20261014.md` 事项 B（改口径 ⇒ 历史因子读数会变）",
];

/// `unmodeled` 的**唯一分派点**（按数据源）。
///
/// 为什么做成函数而不是内联 `match`：这条判据要能被单测钉住 ——
/// 「期货面板不得回显 A 股未建模清单」是**信息正确性**问题（错误信息会让研究者去补
/// 期货根本不存在的概念），靠人读代码守不住（F-3 就是这么漏的：`unmodeled` 与 source 无关）。
pub fn unmodeled_for(source: DataSource) -> &'static [&'static str] {
    match source {
        DataSource::Fut => UNMODELED_FUT,
        _ => UNMODELED,
    }
}

///
/// 生产模式 2026-10-14 实测原话：「面板 `unmodeled` 里写的还是 **A 股规则**（10/20/20/30% + 新股），
/// **期货无对应建模**」—— 这比"少写一行"更坏：**错误信息进到研究者的报告里**，
/// 拿它当"已知缺口清单"会去补一个期货根本就没有的概念（新股/ST/板块涨跌幅）。
///
/// 三条都是**期货的真实缺口**，不是套话：
/// - 涨跌停：期货有板，但**逐日历史涨跌停价本仓拿不到**（`fut_contract.limit_up/limit_down`
///   只有**当日快照**）⇒ 建模缺数据，属**架构性**限制，须显式说明为什么；
/// - 保证金强平：`crates/sim_core/src/fut.rs` 只按**收盘 mark**判强平，盘中穿仓不建模；
/// - 交易成本：手续费已按 `fut_variety` 建（含平今/平昨），但滑点/冲击只有固定跳数近似。
pub const UNMODELED_FUT: &[&str] = &[
    "涨跌停板（期货有板，但**逐日历史涨跌停价本仓拿不到**：`ducklake_fut.fut_contract` 的 \
     `limit_up/limit_down` 只有**当日快照**，历史上无法还原）⇒ 未按板过滤成交",
    "保证金强平的**盘中**穿仓（`sim_core::fut` 只按收盘 mark 判强平；日内最低价击穿保证金线不建模）",
    "交易成本：手续费按品种表建（含平今/平昨），但滑点/冲击只有固定跳数近似",
    "换月价差：**已按连续码实测拼接点建模**（`roll_gap`，见 `apps\\strategy\\sources.py`）—— \
     但仅在合约级 K 线覆盖到的窗口内可识别，识别不到时按 0 处理（**不收费**，偏保守）",
];

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum UniverseMode {
    /// 逐日成分（默认）：区间制成员工按 valid_from≤d≤valid_to 生效
    Daily,
    /// 池快照：忽略区间，池内成员在所有日都算在市
    Static,
}

impl UniverseMode {
    pub fn parse(s: &str) -> Result<Self, String> {
        match s {
            "daily" => Ok(UniverseMode::Daily),
            "static" => Ok(UniverseMode::Static),
            other => Err(format!(
                "bad_args: --universe-mode 只接受 daily|static，实得 {other}"
            )),
        }
    }
    pub fn as_str(&self) -> &'static str {
        match self {
            UniverseMode::Daily => "daily",
            UniverseMode::Static => "static",
        }
    }
}

/// 面板数据源（2026-10-10 新增）：A 股业务层（缺省）或 ETF 事实层。
///
/// **为什么需要**：ETF 不在 `biz.day_adj`（那是 A 股个股域），而在独立事实层 ETF 日线表
/// （`D:\A-data\fact\etf\etf_day` —— 2026-10-17 前在 `parquet_v2\etf`，路径见 `crate::paths`）
/// （CHESHI 迁移 + 腾讯日更，见 `.agents/docs/ETF域迁移与池子系统.md`）。面板口径**完全相同**：
/// 不带前缀的价类列 = 后复权（ETF 事实层的 `*_adj`）、`adj_factor` 同列、`vol` = 股、`amount` = 元
/// （`vwap = amount / vol`）⇒ 下游 223 条因子与 bench 判据**零改动**。注意这是「数据源」不是「域」：
/// ETF 与 A 股同会计口径，故不动 `--market`（域）的 fail-closed 语义。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DataSource {
    Ashare,
    Etf,
    /// 期货（2026-10-13 加）：读 `ducklake_fut.fut_kline` 的**日线**（`freq='1d'`）。
    /// 🔴 三条口径（写死，见 `.agents\docs\期货域.md` §8）：
    /// ① **恒等双视图** —— 期货无复权概念 ⇒ `adj_factor` 恒 **1.0**（与加密域同款先例：
    ///    写成恒等而非缺列，让下游 223 条因子与 bench 判据零改动）；
    /// ② 日期列一律用 **`trading_day`**（**夜盘归下一交易日**后的交易日列），
    ///    **不是 `ts`/`time`**（后者在期货里还是 VARCHAR）；
    /// ③ 横截面用**主力连续码**（`XX0.EXCH`）⇒ **换月跳空未建模**（知情近似，
    ///    与 `fut_trend_ma` 用连续码做研究同一类）。
    Fut,
}

/// ETF 日线事实层 glob（与 apps/strategy/sources.py::_ETF_DAY 同口径）。
///
/// **为何是函数不是常量**：根目录的单一来源是 `crate::paths::FACT_ROOT`，而 Rust 里 `const`
/// 之间不能拼字符串（`concat!` 只吃字面量、不吃常量标识符）⇒ 写成常量就得把盘符再抄一遍
/// —— 那正是本次迁移要消灭的东西。调用点本来就在 `format!` 里，函数零额外成本。
pub fn etf_day_glob() -> String {
    format!("{}/etf/etf_day/*.parquet", crate::paths::fact_root())
}

impl DataSource {
    pub fn parse(s: &str) -> Result<Self, String> {
        match s {
            "ashare" => Ok(DataSource::Ashare),
            "etf" => Ok(DataSource::Etf),
            "fut" => Ok(DataSource::Fut),
            other => Err(format!(
                "bad_args: --source 只接受 ashare|etf|fut，实得 {other}"
            )),
        }
    }
    pub fn as_str(&self) -> &'static str {
        match self {
            DataSource::Ashare => "ashare",
            DataSource::Etf => "etf",
            DataSource::Fut => "fut",
        }
    }
    fn dates_sql(&self) -> String {
        match self {
            DataSource::Ashare => "SELECT DISTINCT CAST(trade_date AS VARCHAR) FROM biz.day_adj WHERE trade_date BETWEEN CAST(? AS DATE) AND CAST(? AS DATE) ORDER BY 1".to_string(),
            DataSource::Etf => format!("SELECT DISTINCT CAST(trade_date AS VARCHAR) FROM read_parquet('{}') WHERE trade_date BETWEEN CAST(? AS DATE) AND CAST(? AS DATE) ORDER BY 1", etf_day_glob()),
            DataSource::Fut => "SELECT DISTINCT CAST(trading_day AS VARCHAR) FROM fut.fut_kline WHERE freq = '1d' AND trading_day BETWEEN CAST(? AS DATE) AND CAST(? AS DATE) ORDER BY 1".to_string(),
        }
    }
    fn last_date_sql(&self) -> String {
        match self {
            DataSource::Ashare => {
                "SELECT CAST(max(trade_date) AS VARCHAR) FROM biz.day_adj".to_string()
            }
            DataSource::Etf => format!(
                "SELECT CAST(max(trade_date) AS VARCHAR) FROM read_parquet('{}')",
                etf_day_glob()
            ),
            DataSource::Fut => {
                "SELECT CAST(max(trading_day) AS VARCHAR) FROM fut.fut_kline WHERE freq = '1d'"
                    .to_string()
            }
        }
    }
    fn calendar_sql(&self) -> String {
        match self {
            DataSource::Ashare => "SELECT DISTINCT CAST(trade_date AS VARCHAR) FROM biz.day_adj WHERE trade_date <= CAST(? AS DATE) ORDER BY 1".to_string(),
            DataSource::Etf => format!("SELECT DISTINCT CAST(trade_date AS VARCHAR) FROM read_parquet('{}') WHERE trade_date <= CAST(? AS DATE) ORDER BY 1", etf_day_glob()),
            DataSource::Fut => "SELECT DISTINCT CAST(trading_day AS VARCHAR) FROM fut.fut_kline WHERE freq = '1d' AND trading_day <= CAST(? AS DATE) ORDER BY 1".to_string(),
        }
    }
    /// 上市日历：A 股读 biz.stock_universe（8 位整数 date）；ETF 没有该表，取**首根 bar**；
    /// 期货同理取**首根日线 bar**（连续码没有"上市日"概念，首根 bar 即其可用起点）
    fn listing_sql(&self) -> String {
        match self {
            DataSource::Ashare => "SELECT ts_code, CAST(CAST(strptime(CAST(list_date AS VARCHAR), '%Y%m%d') AS DATE) AS VARCHAR) FROM biz.stock_universe".to_string(),
            DataSource::Etf => format!("SELECT ts_code, CAST(min(trade_date) AS VARCHAR) FROM read_parquet('{}') GROUP BY 1", etf_day_glob()),
            DataSource::Fut => "SELECT symbol AS ts_code, CAST(min(trading_day) AS VARCHAR) FROM fut.fut_kline WHERE freq = '1d' GROUP BY 1".to_string(),
        }
    }
    fn bars_sql(&self) -> String {
        match self {
            // 🔴 C-01（2026-10-18 数据层审查 · 修复包 D）：**本行集不过滤 `vol = 0` 停牌占位 bar**。
            //
            // 这不是"没人管的疏忽"，而是被 `scripts\v2\质检\因子对拍.py`（门禁「因子域」）
            // **钉死**的共享口径：面板的 (ts_code, date) 键集必须与策略层
            // `sources.materialize_bars_lake` 的 bars 键集**双向 0 差**（因子对拍.py:146-151/189）。
            // ⇒ 单方面给本行加 `vol > 0` 会让该门禁**立刻变红**（实测对拍 FAST 面板窗
            //    2024-01-02~2024-03-29 全市场有 **220** 个 vol=0 键；FULL 窗 2022-01-01~
            //    2026-09-30 有 **7,948** 个）。
            //
            // ⚠️ 与库内指标 `ind.rs:334-338`（日频 `AND vol > 0`）**确为异口径**，但两侧
            // **语义天然不等价**、不能靠"照抄一句 WHERE"对齐：面板是**日期轴**（剔行 ⇒ 该格
            // 变 NaN ⇒ `alpha_ops.rs:590` 的「窗口含任一 NaN ⇒ NaN」把其后 n-1 天**全部毒化**，
            // 实测 n=20 时 7,948 个占位行会毒化 21,889 格 = 受影响标的 bars 的 4.06%），
            // 而 `build-ind` 是**按 code 序列**剔行（窗口跨真实 bar，不留洞）。
            //
            // 裁决权在老板（`.agents\docs\已知陷阱.md` 的 ③ 条「仍待处置」+
            // `工作区\数据系统深度审查_20261013\待拍板事项_20261014.md` 事项 B 的 (a)/(b)/(c)
            // 三口径；实测口径差的影响面：窗口撞上停牌日的格占 2.63%，其中 std20 的相对差
            // p50 5.2% / p95 49% / max 97%，68% 的格是"现状偏低"）。
            // ⇒ **裁决前保持现状**，只把这条口径显式化，不许静默：
            //    ① `UNMODELED` 回显（进每一份 alpha 报告）② `meta.zero_vol_rows` 计数
            //    ③ 单测 `ashare_panel_bars_do_not_filter_zero_volume_pinned_by_parity_gate` 钉住。
            DataSource::Ashare => "SELECT d.ts_code, CAST(d.trade_date AS VARCHAR), d.open, d.high, d.low, d.close, d.vol, d.amount, f.adj_factor FROM biz.day_adj d JOIN _alpha_codes c ON c.ts_code = d.ts_code LEFT JOIN biz.raw_adj_factor f ON f.ts_code = d.ts_code AND f.trade_date = strftime(d.trade_date, '%Y%m%d') WHERE d.trade_date BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)".to_string(),
            DataSource::Etf => format!("SELECT d.ts_code, CAST(d.trade_date AS VARCHAR), d.open_adj, d.high_adj, d.low_adj, d.close_adj, d.vol, d.amount, d.adj_factor FROM read_parquet('{}') d JOIN _alpha_codes c ON c.ts_code = d.ts_code WHERE d.trade_date BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)", etf_day_glob()),
            // 期货：**恒等双视图**（无复权 ⇒ adj_factor 恒 1.0，与加密域同款先例）
            // ⚠️ 列名是 **`volume`** 不是 `vol`（实测 Binder Error 抓出来的：fut_kline 的列是
            //    volume/amount/open/high/low/close —— 与 biz.day_adj 的 `vol` 不同名）
            DataSource::Fut => "SELECT k.symbol AS ts_code, CAST(k.trading_day AS VARCHAR), k.open, k.high, k.low, k.close, k.volume AS vol, k.amount, 1.0 AS adj_factor FROM fut.fut_kline k JOIN _alpha_codes c ON c.ts_code = k.symbol WHERE k.freq = '1d' AND k.trading_day BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)".to_string(),
        }
    }
}
#[derive(Debug, Clone)]
pub struct PanelRequest {
    /// 数据源（ashare = biz 业务层；etf = 事实层 ETF 日线）
    pub source: DataSource,
    pub pool: Option<String>,
    pub codes: Option<Vec<String>>,
    pub universe_mode: UniverseMode,
    pub start: Option<String>,
    pub end: Option<String>,
    pub min_listed_days: i64,
    /// 需要装配的面板列（由因子 `columns_required` 推导；`close` 恒需）
    pub needed: Vec<String>,
    pub limit_days: Option<usize>,
    pub limit_codes: Option<usize>,
    pub sample_seed: u64,
    pub watermark_tolerance_days: i64,
    /// 显式承认"用快照语义跑真时点池会前视"（默认拒绝，见 R-02）
    pub allow_static_pit: bool,
    /// 显式承认"请求窗口只被池区间部分覆盖"（默认拒绝，见 R-03）
    pub allow_partial_coverage: bool,
}

impl Default for PanelRequest {
    fn default() -> Self {
        Self {
            source: DataSource::Ashare,
            pool: None,
            codes: None,
            universe_mode: UniverseMode::Daily,
            start: None,
            end: None,
            min_listed_days: DEFAULT_MIN_LISTED_DAYS,
            needed: vec!["close".to_string()],
            limit_days: None,
            limit_codes: None,
            sample_seed: 0,
            watermark_tolerance_days: DEFAULT_WATERMARK_TOLERANCE_DAYS,
            allow_static_pit: false,
            allow_partial_coverage: false,
        }
    }
}

/// 区间制成员工：一只有效期列表（可有多段 —— 指数成分可能进出多次）
type Intervals = BTreeMap<String, Vec<(Option<String>, Option<String>)>>;

pub struct Panels {
    pub grids: BTreeMap<String, Grid>,
    pub n_dates: usize,
    pub n_codes: usize,
    pub dates: Vec<String>,
    pub codes: Vec<String>,
    /// 每个日期是否进入**评估/导出**（`--limit-days` 采样；全历为全 true）。
    /// ⚠️ 时间轴永远是完整的 —— 这张掩码只决定"谁参与统计/谁落盘"。
    pub eval_keep: Vec<bool>,
    pub meta: Value,
}

/// 确定性采样：固定 seed 的 LCG + 部分 Fisher-Yates（**禁止"取前 N 个"那种有序截断**，
/// 有序截断会引入不可复现的选择偏差）。返回升序下标。
pub fn sample_indices(n: usize, k: usize, seed: u64) -> Vec<usize> {
    if k >= n {
        return (0..n).collect();
    }
    let mut idx: Vec<usize> = (0..n).collect();
    let mut state = seed
        .wrapping_mul(6364136223846793005)
        .wrapping_add(1442695040888963407);
    for i in 0..k {
        state = state
            .wrapping_mul(6364136223846793005)
            .wrapping_add(1442695040888963407);
        let j = i + ((state >> 33) as usize) % (n - i);
        idx.swap(i, j);
    }
    let mut picked: Vec<usize> = idx[..k].to_vec();
    picked.sort_unstable();
    picked
}

/// `(from_exclusive, to_inclusive]` 之间的**交易日**数（`cal` = 升序完整交易日历）。
///
/// R-04（2026-10-08）：池水位守门原先用自然日差 —— 长假后第一个交易日水位还没刷，
/// 自然日差已经是 7~9 天 ⇒ 把"正常运行"判成 rejected。改用交易日差后，
/// 长假期间末日与水位同日 ⇒ 差 0，不会误报。
pub fn trading_days_between(cal: &[String], from_exclusive: &str, to_inclusive: &str) -> i64 {
    if from_exclusive >= to_inclusive {
        return 0;
    }
    let lo = cal.partition_point(|d| d.as_str() <= from_exclusive);
    let hi = cal.partition_point(|d| d.as_str() <= to_inclusive);
    hi.saturating_sub(lo) as i64
}

/// 池**内容覆盖**不足时是否该拒（L3-02 把判据从"写入时间水位"改成这个）。
///
/// 抽成纯函数是为了**可单测**：真实池数据今天恰好都有覆盖（开口成员 / `valid_to` 覆盖到窗口末）
/// ⇒ 严格分支在端到端里跑不到，靠人工造池去触发既慢又脏。判据：
/// - `open_ended`（有 `valid_to IS NULL` 的成员）⇒ **永不拒**：开口 = 覆盖到无限，
///   静态池天然如此，也是修复前"36/40 池再走 3~6 个交易日必被拒"的那个假阳性来源；
/// - `n_mem == 0` ⇒ 不在本判据处理（后面"没有成员"有专门报错）；
/// - 否则 `gap > tol` ⇒ 拒（内容真的不覆盖请求窗口末）。
pub fn coverage_gap_rejects(n_mem: i64, open_ended: bool, gap: i64, tol: i64) -> bool {
    n_mem > 0 && !open_ended && gap > tol
}

/// 覆盖不足的报错文案（**按池类型分派补救命令**；L3-02 修：原文案给的
/// `md_tools strategy pool refresh <名>` 在 md_tools 下**根本不存在** —— refresh 属于
/// `strategy.exe pool`，对 40/40 池都不通）。
pub fn coverage_reject_message(
    pool: &str,
    is_rule_pool: bool,
    end: &str,
    last: &str,
    gap: i64,
    tol: i64,
) -> String {
    let fix = if is_rule_pool {
        format!("`strategy.exe pool refresh {pool}`（规则池：重跑成员 SQL）")
    } else {
        format!(
            "`strategy.exe pool import {pool} <csv> --replace` 或 \
             `strategy.exe pool add {pool} <代码> --from YYYYMMDD`（静态池：补成员区间）"
        )
    };
    format!(
        "rejected: 池 '{pool}' 成员区间只覆盖到 {end}，比请求窗口末日 {last} 落后 {gap} 个**交易日**\
         （容差 {tol}）—— 先跑 {fix}；不静默截断"
    )
}

fn parse_dates(
    conn: &Connection,
    start: &str,
    end: &str,
    source: DataSource,
) -> Result<Vec<String>, String> {
    let sql = source.dates_sql();
    let mut stmt = conn.prepare(&sql).map_err(|e| e.to_string())?;
    let rows = stmt
        .query_map([start, end], |r| r.get::<_, String>(0))
        .map_err(|e| e.to_string())?;
    let mut out = Vec::new();
    for r in rows {
        out.push(r.map_err(|e| e.to_string())?);
    }
    Ok(out)
}

/// 装配。`conn` 必须已挂 `biz`（别名 `biz`）；池相关查询内部自挂 `pools`（别名 `pool`）。
pub fn assemble(conn: &Connection, req: &PanelRequest) -> Result<Panels, String> {
    // ── 0. 区间默认值
    let end: String = match &req.end {
        Some(e) => e.clone(),
        None => conn
            .query_row(&req.source.last_date_sql(), [], |r| r.get(0))
            .map_err(|e| format!("读事实层末日失败: {e}"))?,
    };
    let start = req
        .start
        .clone()
        .unwrap_or_else(|| DEFAULT_START.to_string());

    let dates = parse_dates(conn, &start, &end, req.source)?;
    if dates.is_empty() {
        return Err(format!("rejected: 区间 {start}~{end} 内事实层无交易日"));
    }
    // ⚠️ `--limit-days` **只采样"评估日"，绝不裁剪时间轴**（R-01，2026-10-08 实测修）：
    // 旧实现先把日期采样、再在采样轴上建 Grid ⇒ `ts_mean(close,5)` 变成"5 个抽样日的均值"、
    // H=5 的远期收益跨约 5 周，**且全程不报错**。实测（20 只 × 117 日，--limit-days 30）：
    // 与全历相比共同有效 492 格里**相同率 0.0%**、最大绝对差 0.435。
    // 现在：`dates` 始终是**完整交易日历**，采样只写进 `eval_keep`（谁进入统计/导出）。
    let eval_keep: Vec<bool> = match req.limit_days {
        Some(k) => {
            let mut keep = vec![false; dates.len()];
            for i in sample_indices(dates.len(), k, req.sample_seed) {
                keep[i] = true;
            }
            keep
        }
        None => vec![true; dates.len()],
    };
    let n_eval_days = eval_keep.iter().filter(|k| **k).count();

    // ── 0b. 完整交易日历（`≤ end` 的全部交易日）
    //
    // 两处都要用它，故提前构建：
    //  · **上市满 N 交易日**（R-04 相关）：必须用完整日历算，不能用采样窗口位置
    //    （窗口起点 ≠ 上市起点；2024Q1 窗口只有 58 天，按窗口位置算"上市满 60 日"会把老票也判未满）；
    //  · **池水位守门**：水位差必须按**交易日**数，而不是自然日（长假后自然日差会把正常运行判失败）。
    let mut cal: Vec<String> = {
        let cal_sql = req.source.calendar_sql();
        let mut stmt = conn.prepare(&cal_sql).map_err(|e| e.to_string())?;
        let rows = stmt
            .query_map([end.as_str()], |r| r.get::<_, String>(0))
            .map_err(|e| e.to_string())?;
        let mut v = Vec::new();
        for r in rows {
            v.push(r.map_err(|e| e.to_string())?);
        }
        v
    };
    cal.sort();

    // ── 1. 池：水位守门 + 成员区间（或自定义清单）
    let pool_name: String;
    let mut pool_pit: Option<bool> = None;
    let mut pool_watermark = String::new();
    let mut watermark_lag_trading: Option<i64> = None;
    // L3-02（2026-10-08 审查）：判据改成**内容覆盖**后新增的两个 meta 字段
    let mut pool_coverage_end = String::new();
    let mut pool_coverage_gap_trading: Option<i64> = None;
    let mut pool_coverage_open_ended = false;
    let mut members: Vec<(String, Option<String>, Option<String>)> = Vec::new();

    if let Some(codes) = &req.codes {
        let mut v: Vec<String> = codes.clone();
        v.sort();
        v.dedup();
        members = v.into_iter().map(|c| (c, None, None)).collect();
        pool_name = "<自定义清单>".to_string();
    } else {
        pool_name = req.pool.clone().unwrap_or_else(|| DEFAULT_POOL.to_string());
        crate::lake_attach(conn, "pools", "pool", true).map_err(|e| e.to_string())?;
        let row = conn
            .query_row(
                "SELECT pit, CAST(updated_at AS VARCHAR) FROM pool.pools WHERE name = ?",
                [pool_name.as_str()],
                |r| Ok((r.get::<_, bool>(0)?, r.get::<_, String>(1)?)),
            )
            .map_err(|e| format!("rejected: 池 '{pool_name}' 不存在或读不到（{e}）"))?;
        pool_pit = Some(row.0);
        pool_watermark = row.1;

        // R-02（2026-10-08 新增）：`static` 语义 = **忽略区间**、池内成员在所有日期都算在市。
        // 对 `pit=true` 的真时点池，这等于把**未来成分算进历史在市** ⇒ 前视。
        // 原先只在 meta 回显 `pool_pit`、无任何守卫 ⇒ 误用静默产出前视样本。默认拒绝。
        if req.universe_mode == UniverseMode::Static && row.0 && !req.allow_static_pit {
            return Err(format!(
                "rejected: 池 '{pool_name}' 是 pit=true（真时点）—— `--universe-mode static` 会忽略成员区间，\
                 把未来成分算进历史在市（前视）。请改用 `--universe-mode daily`，\
                 或显式加 `--allow-static-pit` 承担该风险（仅适用静态池）"
            ));
        }

        // ── 覆盖守门（R-04，2026-10-08 改交易日口径；**L3-02 同日再审改判据本体**）
        //
        // 🔴 2026-10-08 审查 L3-02：`pool.pools.updated_at` 是**写入时间**，不是内容水位。
        // 实测 36/40 池的 updated_at 落后事实层 3~6 个交易日 ⇒ 再走 3~6 个交易日，
        // **所有池都会被"水位落后"拒掉**，而它们的成员区间其实完整覆盖请求窗口；
        // 且原文案给的补救命令 `md_tools strategy pool refresh <名>` **根本不存在**
        // （refresh 在 `strategy.exe pool` 下，md_tools 没有 strategy 子命令）——对 40/40 池都不通。
        // 现口径：**按内容判** —— 取成员区间最大 `valid_to`（NULL = 开口 ⇒ 覆盖无限，静态池天然豁免），
        // 与请求窗口末日比交易日差；只有**内容真的不覆盖**才拒。
        // `updated_at` 降级为信息字段（`pool_watermark` + `pool_watermark_role=informational`）。
        let wm_date = pool_watermark.split(' ').next().unwrap_or("").to_string();
        watermark_lag_trading = Some(trading_days_between(&cal, &wm_date, dates.last().unwrap()));
        let cov = conn
            .query_row(
                "SELECT COUNT(*), SUM(CASE WHEN valid_to IS NULL THEN 1 ELSE 0 END), \
                        CAST(MAX(valid_to) AS VARCHAR) \
                 FROM pool.pool_members WHERE pool = ?",
                [pool_name.as_str()],
                |r| {
                    Ok((
                        r.get::<_, i64>(0)?,
                        r.get::<_, Option<i64>>(1)?.unwrap_or(0),
                        r.get::<_, Option<String>>(2)?,
                    ))
                },
            )
            .ok();
        let (n_mem_cov, n_open_cov, cov_end) = cov.unwrap_or((0, 0, None));
        pool_coverage_open_ended = n_open_cov > 0;
        pool_coverage_end = if pool_coverage_open_ended {
            format!(
                "{}（{} 只开口成员 ⇒ 覆盖到无限）",
                cov_end.clone().unwrap_or_default(),
                n_open_cov
            )
        } else {
            cov_end.clone().unwrap_or_default()
        };
        if n_mem_cov > 0 && !pool_coverage_open_ended {
            let end = cov_end.clone().unwrap_or_default();
            let gap = trading_days_between(&cal, &end, dates.last().unwrap());
            pool_coverage_gap_trading = Some(gap);
            if coverage_gap_rejects(
                n_mem_cov,
                pool_coverage_open_ended,
                gap,
                req.watermark_tolerance_days,
            ) {
                return Err(coverage_reject_message(
                    &pool_name,
                    row.0,
                    &end,
                    &dates.last().cloned().unwrap_or_default(),
                    gap,
                    req.watermark_tolerance_days,
                ));
            }
        }

        let mut stmt = conn
            .prepare(
                "SELECT ts_code, CAST(valid_from AS VARCHAR), CAST(valid_to AS VARCHAR) \
                 FROM pool.pool_members WHERE pool = ? ORDER BY ts_code",
            )
            .map_err(|e| e.to_string())?;
        let rows = stmt
            .query_map([pool_name.as_str()], |r| {
                Ok((
                    r.get::<_, String>(0)?,
                    r.get::<_, Option<String>>(1)?,
                    r.get::<_, Option<String>>(2)?,
                ))
            })
            .map_err(|e| e.to_string())?;
        for r in rows {
            members.push(r.map_err(|e| e.to_string())?);
        }
        if members.is_empty() {
            return Err(format!(
                "rejected: 池 '{pool_name}' 没有成员（规则池未物化？）—— 先 `strategy pool refresh {pool_name}`"
            ));
        }
    }

    let mut codes: Vec<String> = members.iter().map(|m| m.0.clone()).collect();
    codes.sort();
    codes.dedup();
    if let Some(k) = req.limit_codes {
        let keep = sample_indices(codes.len(), k, req.sample_seed ^ 0x9E37_79B9);
        codes = keep.into_iter().map(|i| codes[i].clone()).collect();
    }
    let n_dates = dates.len();
    let n_codes = codes.len();
    // 内存守卫（R-05，2026-10-08 按**实测**重新标定）。
    //
    // 旧实现：`est_gb = cells * 8 * 12 / 1e9`（96 B/格，阈值 3GB）—— 系数是拍的。
    // 实测（`alpha panel` 2016-01-04~2024-03-29，采样 WorkingSet 峰值）：
    //   · 2000 只 × 2003 日 = 4.01M 格 → 峰值 **1672 MB**（438 B/格）
    //   · 5841 只 × 2003 日 = 11.70M 格 → 峰值 **2579 MB**（231 B/格）
    // ⇒ B/格**不是常数**（DuckDB 连接/查询缓冲是固定开销大头）。线性拟合：
    //   峰值 ≈ **1.2 GB + 118 B/格**；旧公式在 11.7M 格上估 1.12 GB 而实际 2.58 GB（**低估 2.3×**）
    //   ⇒ 更大窗口会在"守卫放行"的情况下顶到 4GB 上限。
    // 现用实测拟合 + **1.3 安全系数**（装配列更多时 Grid 更多），阈值 = 仓规脚本上限 4GB。
    let cells = (n_dates as f64) * (n_codes as f64);
    let est_gb = MEM_EST_FIXED_GB + MEM_EST_B_PER_CELL * 1.3 * cells / 1e9;
    if est_gb > MEM_LIMIT_GB {
        return Err(format!(
            "rejected: 面板 {n_codes} 只 × {n_dates} 日 = {:.2}M 格，估算峰值 ~{est_gb:.2} GB 超过 {MEM_LIMIT_GB} GB 上限 \
             —— 用 --limit-days/--limit-codes 固定 seed 采样，或缩小区间（估算口径见 alpha_panel.rs 注释）",
            cells / 1e6
        ));
    }
    let date_pos: BTreeMap<&str, usize> = dates
        .iter()
        .enumerate()
        .map(|(i, d)| (d.as_str(), i))
        .collect();
    let code_pos: BTreeMap<&str, usize> = codes
        .iter()
        .enumerate()
        .map(|(i, c)| (c.as_str(), i))
        .collect();

    // ── 2. 上市日历（用于"上市满 N 交易日"）与池区间 → in_universe
    //
    // ⚠️ 关键口径：必须用**完整交易日历**算"上市满 N 日"，不能用采样窗口里的位置 ——
    // 窗口起点不是上市起点（实测踩过：2024Q1 窗口只有 58 个交易日，若按窗口位置算
    // "上市满 60 日"，1991 年上市的老票也会被判"未满"，遮完 universe 后全 NaN）。
    // `cal` 已在 §0b 构建（水位守门也要用），这里直接用。
    let cal_pos: BTreeMap<&str, usize> = cal
        .iter()
        .enumerate()
        .map(|(i, d)| (d.as_str(), i))
        .collect();
    let mut eligible_cal: BTreeMap<String, usize> = BTreeMap::new();
    let mut codes_without_list_date = 0usize;
    {
        // ⚠️ `stock_universe.list_date` 是 **8 位整数（20240119）**，不是 DATE！
        // 必须 strptime 成 DATE 再取 ISO 字符串，否则与 `2024-01-19` 做字符串比较时
        // 字典序会判"所有 ISO 日期都小于它" ⇒ **2024 年以后上市的新股被整体判为未上市**
        // （S5 对拍实测：30 只 2024 新股 × 31 日 = 940 格与策略层不一致，全是这个原因）。
        let list_sql = req.source.listing_sql();
        let mut stmt = conn.prepare(&list_sql).map_err(|e| e.to_string())?;
        let rows = stmt
            .query_map([], |r| {
                Ok((r.get::<_, String>(0)?, r.get::<_, Option<String>>(1)?))
            })
            .map_err(|e| e.to_string())?;
        for r in rows {
            let (c, ld) = r.map_err(|e| e.to_string())?;
            match ld {
                Some(ld) => {
                    // 上市日起的第 N 个交易日（在完整日历上的下标）
                    let first = cal.partition_point(|x| x.as_str() < ld.as_str());
                    eligible_cal.insert(c, first + req.min_listed_days.max(0) as usize);
                }
                None => {
                    // list_date 不可解析 ⇒ fail-closed（宁可排除，也不假装它已上市）
                    codes_without_list_date += 1;
                    eligible_cal.insert(c, usize::MAX);
                }
            }
        }
    }
    let mut intervals: Intervals = BTreeMap::new();
    for (c, f, t) in &members {
        intervals
            .entry(c.clone())
            .or_default()
            .push((f.clone(), t.clone()));
    }

    // ── 2b. 池覆盖守卫（R-03，2026-10-08 新增）
    //
    // 现状缺口：`pool.pool_members` 查询**不带日期过滤**，若请求窗口早于池覆盖起点
    // （如 2016 起 + 2022 起建的 csi300_pit），早年所有日期都会被算成"池外" ⇒
    // **静默少样本**（只有 `in_universe_ratio` 变小，没有任何告警）。
    // 策略层有 `pool resolve --strict`（解析 0 行即 rejected）的同款判据，alpha 侧原先没有。
    let mut cov_days = 0usize;
    let mut cov_first = String::new();
    let mut cov_last = String::new();
    if req.codes.is_none() {
        let mut cov = vec![false; dates.len()];
        for ivs in intervals.values() {
            for (f, t) in ivs {
                let lo = match f {
                    Some(f) => dates.partition_point(|d| d.as_str() < f.as_str()),
                    None => 0,
                };
                let hi = match t {
                    Some(t) => dates.partition_point(|d| d.as_str() <= t.as_str()),
                    None => dates.len(),
                };
                for flag in cov.iter_mut().take(hi.min(dates.len())).skip(lo) {
                    *flag = true;
                }
            }
        }
        cov_days = cov.iter().filter(|v| **v).count();
        if let Some(i) = cov.iter().position(|v| *v) {
            cov_first = dates[i].clone();
        }
        if let Some(i) = cov.iter().rposition(|v| *v) {
            cov_last = dates[i].clone();
        }
        let ratio = cov_days as f64 / dates.len().max(1) as f64;
        if cov_days == 0 {
            return Err(format!(
                "rejected: 池 '{pool_name}' 的区间**完全不覆盖**请求窗口 {start}~{end}（{} 个交易日）—— \
                 先 `strategy pool refresh {pool_name}`，或改请求区间；不静默产出空样本",
                dates.len()
            ));
        }
        // 阈值收紧（2026-10-08 实测后定）：**任何缺口都必须显式放行**。
        // 起初定 50%，实测 csi300_pit（覆盖自 2022-01）请求 2020 起时覆盖率 69.7% ⇒ 静默放行、
        // 早年 30% 样本无声丢失 —— 正是这条守卫要防的事。现改为 ratio < 1.0 即拒，
        // 用 `--allow-partial-coverage` 显式承担（并 WARN 出行）。
        if ratio < 1.0 && !req.allow_partial_coverage {
            return Err(format!(
                "rejected: 池 '{pool_name}' 只覆盖请求窗口的 {:.1}%（{cov_days}/{} 天；覆盖 {cov_first} ~ {cov_last}）\
                 —— 换区间、refresh 池，或显式加 --allow-partial-coverage 承担样本缺口",
                ratio * 100.0,
                dates.len()
            ));
        }
    }

    let mut universe = Grid::new(n_dates, n_codes);
    for (ci, c) in codes.iter().enumerate() {
        let eligible = eligible_cal.get(c).copied().unwrap_or(usize::MAX);
        let ivs = intervals.get(c);
        for (di, d) in dates.iter().enumerate() {
            let listed_enough = cal_pos
                .get(d.as_str())
                .map(|ci_| *ci_ >= eligible)
                .unwrap_or(false);
            if !listed_enough {
                continue;
            }
            let in_pool = match req.universe_mode {
                UniverseMode::Static => ivs.is_some(),
                UniverseMode::Daily => ivs
                    .map(|v| {
                        v.iter().any(|(f, t)| {
                            f.as_deref().map(|f| d.as_str() >= f).unwrap_or(true)
                                && t.as_deref().map(|t| d.as_str() <= t).unwrap_or(true)
                        })
                    })
                    .unwrap_or(false),
            };
            if in_pool {
                universe.set(ci, di, 1.0);
            }
        }
    }

    // 🔴 2026-10-08 审查 L1-03：`--codes` 路径此前**不填覆盖率** ⇒ meta 恒
    // `universe_coverage_days=0 / ratio=0.0 / range=["",""]`，消费侧（`warn_partial_coverage`）
    // 每次 `--codes` 运行都打假 WARN「池覆盖不足…早年样本缺失」，而实际 `in_universe_ratio` 正常。
    // 现按**来源分派**并显式标注 `universe_coverage_basis`：
    //   `pool_intervals` = 池区间 ∩ 请求窗口（真正会缺的那条，上面已算）
    //   `codes_input`    = 用户显式给清单 ⇒ 不存在"池覆盖缺口"；覆盖率取**实际可用宇宙日**
    //                      （≥1 只 `in_universe` 的日期占比 —— 清单里代码上市晚/退市时会如实反映）
    let mut cov_basis = "pool_intervals";
    if req.codes.is_some() {
        cov_basis = "codes_input";
        let day_has_code: Vec<bool> = (0..n_dates)
            .map(|di| (0..n_codes).any(|ci| !universe.at(ci, di).is_nan()))
            .collect();
        cov_days = day_has_code.iter().filter(|v| **v).count();
        cov_first = day_has_code
            .iter()
            .position(|v| *v)
            .map(|i| dates[i].clone())
            .unwrap_or_default();
        cov_last = day_has_code
            .iter()
            .rposition(|v| *v)
            .map(|i| dates[i].clone())
            .unwrap_or_default();
    }

    // ── 3. 行情：一次性流式读入（只取采样后的标的）
    let need = |name: &str| req.needed.iter().any(|n| n == name) || name == "close";
    let need_amount = need("amount") || need("vwap") || need("raw_vwap");
    let need_vol = need("volume") || need("vwap") || need("raw_vwap");
    let need_fac = need("adj_factor")
        // 🔴 2026-10-08 CRITICAL-01：`vwap` 现在是后复权派生列 ⇒ 也依赖 adj_factor
        // （漏了这条会让 vwap 全 NaN 或恒为原始价，正是本次修的那个静默错算）。
        || need("vwap")
        || need("raw_open")
        || need("raw_high")
        || need("raw_low")
        || need("raw_close");

    let mut g_close = Grid::new(n_dates, n_codes);
    let mut g_open = Grid::new(n_dates, n_codes);
    let mut g_high = Grid::new(n_dates, n_codes);
    let mut g_low = Grid::new(n_dates, n_codes);
    let mut g_vol = Grid::new(n_dates, n_codes);
    let mut g_amt = Grid::new(n_dates, n_codes);
    let mut g_fac = Grid::new(n_dates, n_codes);
    let mut rows_read = 0i64;

    {
        // 只装配采样后的标的：临时表 join（避免 5000+ 个 IN 字面量）
        conn.execute(
            "CREATE OR REPLACE TEMP TABLE _alpha_codes(ts_code VARCHAR)",
            [],
        )
        .map_err(|e| e.to_string())?;
        {
            let mut app = conn.appender("_alpha_codes").map_err(|e| e.to_string())?;
            for c in &codes {
                app.append_row([c.as_str()]).map_err(|e| e.to_string())?;
            }
            app.flush().map_err(|e| e.to_string())?;
        }
        let sql = req.source.bars_sql();
        let mut stmt = conn.prepare(&sql).map_err(|e| e.to_string())?;
        let rows = stmt
            .query_map([start.as_str(), end.as_str()], |r| {
                Ok((
                    r.get::<_, String>(0)?,
                    r.get::<_, String>(1)?,
                    r.get::<_, f64>(2)?,
                    r.get::<_, f64>(3)?,
                    r.get::<_, f64>(4)?,
                    r.get::<_, f64>(5)?,
                    r.get::<_, f64>(6)?,
                    // ⚠️ `amount` 允许 NULL（2026-10-13 加，为期货源）：**期货源侧没有成交额**
                    // （新浪响应只有 d/o/h/l/c/v/p ⇒ `fut_kline.amount` 全周期 100% NULL，
                    // 见 `.agents\docs\期货域.md` §8），而 A 股/ETF 恒非空 ⇒ 行为不变。
                    // 🔴 **缺值用 `NAN` 不用 `0`**：`0` 会让 `vwap = amount/vol` 静默算出 0，
                    // 下游因子照跑、数字自洽但**全错**；`NAN` 则会让相关因子产出 NaN 被过滤
                    // （"明确不可用"优于"静默错"）。元组类型不变 ⇒ 下游零改动。
                    r.get::<_, Option<f64>>(7)?.unwrap_or(f64::NAN),
                    r.get::<_, Option<f64>>(8)?,
                ))
            })
            .map_err(|e| e.to_string())?;
        for row in rows {
            let (ts, dt, o, h, l, c, v, a, fac) = row.map_err(|e| e.to_string())?;
            let (Some(&ci), Some(&di)) = (code_pos.get(ts.as_str()), date_pos.get(dt.as_str()))
            else {
                continue; // 采样外的日期（limit-days）直接跳过
            };
            g_close.set(ci, di, c);
            g_open.set(ci, di, o);
            g_high.set(ci, di, h);
            g_low.set(ci, di, l);
            g_vol.set(ci, di, v);
            g_amt.set(ci, di, a);
            g_fac.set(ci, di, fac.unwrap_or(f64::NAN));
            rows_read += 1;
        }
    }

    // ── 4. 组装需要的列
    let mut grids: BTreeMap<String, Grid> = BTreeMap::new();
    let put = |name: &str, g: Grid, grids: &mut BTreeMap<String, Grid>| {
        grids.insert(name.to_string(), g);
    };
    put("close", g_close.clone(), &mut grids);
    if need("open") {
        put("open", g_open.clone(), &mut grids);
    }
    if need("high") {
        put("high", g_high.clone(), &mut grids);
    }
    if need("low") {
        put("low", g_low.clone(), &mut grids);
    }
    if need_vol {
        put("volume", g_vol.clone(), &mut grids);
    }
    if need_amount {
        put("amount", g_amt.clone(), &mut grids);
    }
    if need_fac {
        put("adj_factor", g_fac.clone(), &mut grids);
    }
    if need("vwap") || need("raw_vwap") {
        // R1 定论：本仓 vol 单位=股、amount 单位=元 ⇒ **原始价** vwap = amount/vol
        // （不是参考仓的 tushare 公式 amount×1000/(vol×100+1)，那在本仓差 10 倍）。
        //
        // 🔴 2026-10-08 新模块审查 CRITICAL-01：面板的 `vwap` **必须与 `close` 同视图**，
        // 否则 `vwap - close` 这类同层混用会被 adj_factor 支配 —— 实测 `alpha101_042` 的值
        // 与 (1-f)/(1+f) 的逐日秩相关 0.83~0.88（300 只/117 日口径 0.577），
        // 而与「同视图反事实」只有 0.02~0.07 ⇒ 因子在测复权因子，不是在测「收盘对均价」。
        // 现口径：`vwap` = amount/vol × adj_factor（后复权，与 open/high/low/close 一致）；
        // 原始价口径显式命名 `raw_vwap`（与 raw_* 命名约定一致）。
        let mut vw = Grid::new(n_dates, n_codes);
        let mut raw_vw = Grid::new(n_dates, n_codes);
        for i in 0..vw.data.len() {
            let (a, v, f) = (g_amt.data[i], g_vol.data[i], g_fac.data[i]);
            let base = if a.is_nan() || v.is_nan() || v <= 0.0 {
                f64::NAN
            } else {
                a / v
            };
            raw_vw.data[i] = base;
            vw.data[i] = if base.is_nan() || f.is_nan() || f <= 0.0 {
                f64::NAN
            } else {
                base * f
            };
        }
        if need("vwap") {
            put("vwap", vw, &mut grids);
        }
        if need("raw_vwap") {
            put("raw_vwap", raw_vw, &mut grids);
        }
    }
    if need("raw_close") || need("raw_high") || need("raw_low") || need("raw_open") {
        let raw = |src: &Grid| -> Grid {
            let mut g = Grid::new(n_dates, n_codes);
            for i in 0..g.data.len() {
                let (p, f) = (src.data[i], g_fac.data[i]);
                g.data[i] = if p.is_nan() || f.is_nan() || f <= 0.0 {
                    f64::NAN
                } else {
                    p / f
                };
            }
            g
        };
        if need("raw_close") {
            put("raw_close", raw(&g_close), &mut grids);
        }
        if need("raw_open") {
            put("raw_open", raw(&g_open), &mut grids);
        }
        if need("raw_high") {
            put("raw_high", raw(&g_high), &mut grids);
        }
        if need("raw_low") {
            put("raw_low", raw(&g_low), &mut grids);
        }
    }
    put("in_universe", universe.clone(), &mut grids);

    let nan_close = g_close.data.iter().filter(|v| v.is_nan()).count() as f64
        / (n_dates * n_codes).max(1) as f64;
    let in_uni = universe.data.iter().filter(|v| !v.is_nan()).count() as f64
        / (n_dates * n_codes).max(1) as f64;
    // C-01：把"面板不过滤 vol=0 停牌占位 bar"这条口径差变成**可读的读数**（见 count_zero_vol）。
    let zero_vol_rows = count_zero_vol(&g_vol);
    let zero_vol_ratio = zero_vol_rows as f64 / (n_dates * n_codes).max(1) as f64;
    let meta = json!({
        "pool": pool_name,
        "pool_pit": pool_pit,
        "pool_watermark": pool_watermark,
        "pool_watermark_role": "informational",
        "watermark_lag_trading_days": watermark_lag_trading,
        "pool_coverage_end": pool_coverage_end,
        "pool_coverage_gap_trading_days": pool_coverage_gap_trading,
        "pool_coverage_open_ended": pool_coverage_open_ended,
        "source": req.source.as_str(),
        "universe_mode": req.universe_mode.as_str(),
        "start": start,
        "end": end,
        "n_dates": n_dates,
        "n_codes": n_codes,
        "rows_read": rows_read,
        "nan_ratio_close": nan_close,
        "in_universe_ratio": in_uni,
        // C-01（2026-10-18）：`vol<=0` 的行数（A 股/ETF = 停牌占位 bar；期货同理但语义不同）。
        // 面板**不过滤**它们（见 bars_sql 注释），而 `build-ind` 剔除 ⇒ 两套口径的差这一行可见。
        "zero_vol_rows": zero_vol_rows,
        "zero_vol_ratio": zero_vol_ratio,
        "min_listed_days": req.min_listed_days,
        "codes_without_list_date": codes_without_list_date,
        "universe_coverage_days": cov_days,
        "universe_coverage_ratio": cov_days as f64 / dates.len().max(1) as f64,
        "universe_covered_range": [cov_first, cov_last],
        "universe_coverage_basis": cov_basis,
        "eval_days": n_eval_days,
        "limit_days_is_eval_only": true,
        "mem_estimate_gb": est_gb,
        "sampled": {"days": req.limit_days, "codes": req.limit_codes, "seed": req.sample_seed},
        "unmodeled": unmodeled_for(req.source),
    });

    Ok(Panels {
        grids,
        n_dates,
        n_codes,
        dates,
        codes,
        eval_keep,
        meta,
    })
}

/// 可交易性遮罩（S6 IC 层用）：入场日**原始价**一字板（`raw_high == raw_low`）、
/// 停牌（缺失）或**零成交（`vol <= 0`）** ⇒ 遮蔽。需要面板里有 `raw_high`/`raw_low`；
/// `volume` 可选（有则加判零成交 —— R-06，2026-10-08 补）。
///
/// ⚠️ 仍是**近似**：精确涨跌幅限制（10/20/20/30% + 新股前 5 日不设限）、PIT ST 名单未建模，
/// 见 `UNMODELED`。零成交这一条是廉价且确定的补强：一字板之外的"整天没成交"同样不可成交。
pub fn tradable_mask(panels: &Panels) -> Result<Grid, String> {
    let hi = panels
        .grids
        .get("raw_high")
        .ok_or_else(|| "可交易性判定需要 raw_high 列（面板未装配）".to_string())?;
    let lo = panels
        .grids
        .get("raw_low")
        .ok_or_else(|| "可交易性判定需要 raw_low 列（面板未装配）".to_string())?;
    let vol = panels.grids.get("volume");
    let mut g = Grid::new(panels.n_dates, panels.n_codes);
    for i in 0..g.data.len() {
        let (h, l) = (hi.data[i], lo.data[i]);
        let no_trade = vol
            .map(|v| v.data[i] <= 0.0 || v.data[i].is_nan())
            .unwrap_or(false);
        // 有价、非一字板、且当日有成交 ⇒ 可交易
        g.data[i] = if h.is_nan() || l.is_nan() || h == l || no_trade {
            f64::NAN
        } else {
            1.0
        };
    }
    Ok(g)
}

/// C-01（2026-10-18 数据层审查 · 修复包 D）：数出面板输入里 `vol <= 0` 的格数。
///
/// **为什么要有这个计数**：面板**不过滤** `vol=0` 停牌占位 bar（口径见 `bars_sql` 的
/// A 股分支注释），而库内指标 `build-ind` 剔除它们 —— 这条口径差此前**完全不可见**
/// （没有任何判据/读数指向它）。把它放进 `meta`，任何一次 `alpha panel` / `alpha bench`
/// 都会带着这个数出报告，研究者不必读源码就知道本次窗口里混了多少占位行。
///
/// 语义：`NaN`（该格根本没有 bar = 真缺失）**不计**；`0` 与负值都计（负值属脏值，
/// 由 t5 的不可能值护栏另判，这里只保证"非正成交量"都被看见）。
pub fn count_zero_vol(g_vol: &Grid) -> i64 {
    g_vol
        .data
        .iter()
        .filter(|v| !v.is_nan() && **v <= 0.0)
        .count() as i64
}

/// 读**基准指数**的开盘价并按面板日期对齐（缺该交易日 ⇒ NaN）；返回 `(价格, 缺失天数)`。
///
/// ⚠️ 用 `open` 而非 `close`：本仓因子前瞻收益是**开盘→开盘**（`p[t+1+H]/p[t+1] − 1`），
/// 基准必须同口径 —— 否则"超额"里会混进半根 bar 的口径差，看起来像 alpha。
/// 指数库 `idx.idx_day`（19 只：宽基 + 中证行业；**无中证全指**，最宽为 000300/000905）。
pub fn benchmark_opens(
    conn: &Connection,
    code: &str,
    dates: &[String],
) -> Result<(Vec<f64>, usize), String> {
    let mut stmt = conn
        .prepare(
            "SELECT CAST(trade_date AS VARCHAR), open FROM idx.idx_day \
             WHERE ts_code = ? ORDER BY trade_date",
        )
        .map_err(|e| format!("基准查询准备失败：{e}"))?;
    let rows = stmt
        .query_map([code], |r| {
            Ok((r.get::<_, String>(0)?, r.get::<_, f64>(1)?))
        })
        .map_err(|e| format!("基准查询失败：{e}"))?;
    let mut m: std::collections::BTreeMap<String, f64> = std::collections::BTreeMap::new();
    for r in rows {
        let (d, o) = r.map_err(|e| e.to_string())?;
        m.insert(d, o);
    }
    if m.is_empty() {
        return Err(format!(
            "基准 `{code}` 在 idx.idx_day 无数据（可选：000001.SH/000300.SH/000905.SH/000852.SH/399006.SZ 及 000910~000919.SH 行业指数）"
        ));
    }
    let mut out = Vec::with_capacity(dates.len());
    let mut miss = 0usize;
    for d in dates {
        match m.get(d) {
            Some(v) => out.push(*v),
            None => {
                out.push(f64::NAN);
                miss += 1;
            }
        }
    }
    Ok((out, miss))
}

/// 把宽矩阵按 long 格式（`ts_code,date,<列…>`）导出为 CSV；`.parquet` 时先用 duckdb 转。
///
/// **流式写**（`BufWriter`）：全市场 10 年有 1500 万行，先拼成一个 String 会额外吃几百 MB
/// 峰值内存（实测 43.8s / 15.25M 行那次就是），且与"内存守卫 ≤3GB"的精神相悖。
pub fn write_long(
    conn: &Connection,
    panels: &Panels,
    cols: &[String],
    out: &str,
) -> Result<i64, String> {
    use std::io::Write;
    let (target, tmp) = if out.to_ascii_lowercase().ends_with(".parquet") {
        (out.to_string(), Some(format!("{out}.tmp.csv")))
    } else {
        (out.to_string(), None)
    };
    let path = tmp.clone().unwrap_or_else(|| target.clone());
    let file = std::fs::File::create(&path).map_err(|e| format!("创建 {path} 失败: {e}"))?;
    let mut w = std::io::BufWriter::new(file);
    let mut head = String::from("ts_code,date");
    for c in cols {
        head.push(',');
        head.push_str(c);
    }
    writeln!(w, "{head}").map_err(|e| e.to_string())?;

    // 列指针先取出来（避免内层循环反复查 map）
    let grids: Vec<Option<&Grid>> = cols.iter().map(|c| panels.grids.get(c)).collect();
    let mut line = String::new();
    let mut n = 0i64;
    for ci in 0..panels.n_codes {
        for di in 0..panels.n_dates {
            // `--limit-days` 只裁剪**导出/评估日**（R-01）；时间轴与窗口始终按完整日历算
            if !panels.eval_keep.get(di).copied().unwrap_or(true) {
                continue;
            }
            line.clear();
            line.push_str(&panels.codes[ci]);
            line.push(',');
            line.push_str(&panels.dates[di]);
            for g in &grids {
                line.push(',');
                if let Some(g) = g {
                    let v = g.at(ci, di);
                    if !v.is_nan() {
                        // `{}` 是 Rust 的最短往返格式（与金标 long 口径一致）；NaN 留空 = 缺失
                        line.push_str(&format!("{v}"));
                    }
                }
            }
            writeln!(w, "{line}").map_err(|e| e.to_string())?;
            n += 1;
        }
    }
    w.flush().map_err(|e| e.to_string())?;
    drop(w);
    if let Some(t) = tmp {
        conn.execute(
            &format!(
                "COPY (SELECT * FROM read_csv_auto('{}', header=true)) TO '{}' (FORMAT PARQUET)",
                t.replace('\\', "/"),
                target.replace('\\', "/")
            ),
            [],
        )
        .map_err(|e| format!("转 parquet 失败: {e}"))?;
        let _ = std::fs::remove_file(&t);
    }
    Ok(n)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// 🔴 F-3（2026-10-14 缺陷单）：`unmodeled` 必须**按数据源分派**。
    /// 修前 `UNMODELED` 是常量、与 source 无关 ⇒ `panel --source fut` 回显
    /// 「10/20/20/30% 板块规则 + 新股前 5 日不设限 / ST 状态」—— **期货没有这些概念**，
    /// 等于把错误信息交给研究者（生产模式 2026-10-14 实测原话）。
    /// 负例自证：把 `unmodeled_for` 改回无条件返回 `UNMODELED` ⇒ 本用例红。
    #[test]
    fn unmodeled_is_dispatched_by_source() {
        let fut = unmodeled_for(DataSource::Fut);
        let ash = unmodeled_for(DataSource::Ashare);
        // 期货清单：必须提"涨跌停"，**不得**出现 A 股专有概念
        assert!(
            fut.iter().any(|s| s.contains("涨跌停")),
            "期货清单必须写涨跌停缺口：{fut:?}"
        );
        for bad in ["新股", "ST 状态", "板块规则", "流通市值"] {
            assert!(
                !fut.iter().any(|s| s.contains(bad)),
                "期货 unmodeled 混入 A 股概念 {bad:?}：{fut:?}"
            );
        }
        // A 股清单**逐字不变**（历史结论与文档引用都对着它）
        assert!(
            ash.iter().any(|s| s.contains("新股前 5 日不设限")),
            "{ash:?}"
        );
        assert!(ash.iter().any(|s| s.contains("ST 状态")), "{ash:?}");
        assert_ne!(fut, ash, "两源清单不应相同");
    }

    #[test]
    fn coverage_gate_is_content_based_not_write_time() {
        // 开口成员（静态池/未关区间）⇒ 永不拒，哪怕写入时间很旧（这正是修复前的假阳性来源）
        assert!(!coverage_gap_rejects(300, true, 999, 5));
        // 无成员 ⇒ 本判据不管（后面有专门报错）
        assert!(!coverage_gap_rejects(0, false, 999, 5));
        // 内容真缺 ⇒ 拒
        assert!(coverage_gap_rejects(300, false, 6, 5));
        // 容差内 / 覆盖到窗口末 ⇒ 不拒
        assert!(!coverage_gap_rejects(300, false, 5, 5));
        assert!(!coverage_gap_rejects(300, false, 0, 5));
    }

    /// L3-02：补救命令必须**按池类型分派**，且原文案里那个不存在的
    /// `md_tools strategy pool refresh` 不许再出现（refresh 在 `strategy.exe pool` 下）。
    #[test]
    fn coverage_message_points_at_real_commands() {
        let rule = coverage_reject_message("csi300_pit", true, "2026-06-12", "2026-09-30", 75, 5);
        assert!(
            rule.contains("strategy.exe pool refresh csi300_pit"),
            "{rule}"
        );
        let stat = coverage_reject_message("csi300_real", false, "2026-06-12", "2026-09-30", 75, 5);
        assert!(
            stat.contains("strategy.exe pool import csi300_real"),
            "{stat}"
        );
        assert!(stat.contains("strategy.exe pool add"), "{stat}");
        for m in [&rule, &stat] {
            assert!(
                !m.contains("md_tools strategy pool"),
                "不许给不存在的命令：{m}"
            );
            assert!(m.contains("75 个**交易日**") && m.contains("容差 5"), "{m}");
        }
    }

    /// 采样必须是**固定 seed 可复现**、且**不是有序截断**（"取前 N 个"会引入选择偏差）。
    #[test]
    fn sample_is_seeded_and_not_a_prefix() {
        let a = sample_indices(1000, 10, 7);
        let b = sample_indices(1000, 10, 7);
        assert_eq!(a, b, "同 seed 必须完全一致");
        assert_eq!(a.len(), 10);
        assert!(a.iter().all(|v| *v < 1000));
        let mut sorted = a.clone();
        sorted.sort_unstable();
        assert_eq!(sorted, a, "返回下标应为升序（便于索引）");
        // 与"取前 10 个"必须不同 —— 否则就是有序截断
        assert_ne!(a, (0..10).collect::<Vec<_>>(), "采样退化成前缀截断");
        let c = sample_indices(1000, 10, 8);
        assert_ne!(a, c, "换 seed 应该换样本");
    }

    #[test]
    fn sample_k_ge_n_returns_all() {
        assert_eq!(sample_indices(5, 5, 1), vec![0, 1, 2, 3, 4]);
        assert_eq!(sample_indices(5, 99, 1), vec![0, 1, 2, 3, 4]);
    }

    #[test]
    fn universe_mode_parses_and_fails_closed() {
        assert_eq!(UniverseMode::parse("daily").unwrap(), UniverseMode::Daily);
        assert_eq!(UniverseMode::parse("static").unwrap(), UniverseMode::Static);
        let e = UniverseMode::parse("snapshot").unwrap_err();
        assert!(e.contains("daily|static"), "{e}");
    }

    /// R-06 回归：可交易性 = 有原始价 ∧ 非一字板 ∧ 有成交。
    #[test]
    fn tradable_mask_rejects_limit_board_and_zero_volume() {
        let (nd, nc) = (1usize, 4usize);
        let g = |vals: [f64; 4]| {
            let mut gr = Grid::new(nd, nc);
            for (i, v) in vals.iter().enumerate() {
                gr.data[i] = *v;
            }
            gr
        };
        let mut grids: BTreeMap<String, Grid> = BTreeMap::new();
        grids.insert("raw_high".into(), g([10.0, 10.0, 10.5, 10.0]));
        grids.insert("raw_low".into(), g([10.0, 9.5, 10.2, 9.8]));
        grids.insert("volume".into(), g([100.0, 100.0, 0.0, f64::NAN]));
        let panels = Panels {
            grids,
            n_dates: nd,
            n_codes: nc,
            dates: vec!["2024-01-02".into()],
            codes: vec!["a".into(), "b".into(), "c".into(), "d".into()],
            eval_keep: vec![true],
            meta: json!({}),
        };
        let m = tradable_mask(&panels).unwrap();
        assert!(m.data[0].is_nan(), "一字板（high==low）⇒ 不可交易");
        assert_eq!(m.data[1], 1.0, "有价有量且非一字板 ⇒ 可交易");
        assert!(m.data[2].is_nan(), "零成交（vol==0）⇒ 不可交易（R-06 补）");
        assert!(m.data[3].is_nan(), "量为缺失 ⇒ 不可交易");
    }

    /// R-04 回归：水位差按**交易日**数，长假不误报。
    #[test]
    fn trading_day_lag_ignores_holiday_gaps() {
        // 2024-02-05(一) 之后是春节休市（02-06~02-16 非交易日），02-19(一) 才恢复
        let cal: Vec<String> = [
            "2024-02-01",
            "2024-02-02",
            "2024-02-05",
            "2024-02-19",
            "2024-02-20",
            "2024-02-21",
            "2024-02-22",
        ]
        .iter()
        .map(|s| s.to_string())
        .collect();
        // 水位停在节前最后一个交易日：
        //  自然日差（旧口径）= 02-05 → 02-22 = 17 天 > 5 ⇒ 误报 rejected
        //  交易日差（新口径）= (02-05, 02-22] = 4 个交易日 ⇒ 正常
        assert_eq!(trading_days_between(&cal, "2024-02-05", "2024-02-22"), 4);
        // 水位就是末日 ⇒ 0
        assert_eq!(trading_days_between(&cal, "2024-02-22", "2024-02-22"), 0);
        // 水位比末日新（池比数据还新，正常）⇒ 0，不出现负滞后
        assert_eq!(trading_days_between(&cal, "2024-03-01", "2024-02-22"), 0);
        // 落后 6 个交易日 ⇒ 超默认容差 5
        assert_eq!(trading_days_between(&cal, "2024-01-31", "2024-02-22"), 7);
    }

    /// 🔴 C-01（2026-10-18 数据层审查 · 修复包 D）：**面板日频行集口径钉**。
    ///
    /// 本仓有两条并存的日频口径（`.agents\docs\已知陷阱.md` 的 ③ 条）：
    /// - 库内指标：`ind.rs:334-338` 日频 `AND vol > 0`（剔 `vol=0` 停牌占位 bar）；
    /// - 面板 / 策略装配：**不过滤**（本用例钉住的那一侧）。
    ///
    /// 后者**不是自由选择**：`scripts\v2\质检\因子对拍.py`（门禁「因子域」）要求
    /// 「面板 (ts_code, date) 键集 ≡ 策略层 bars 键集」双向 0 差，单方面加过滤 ⇒ 门禁立刻变红
    /// （实测对拍 FAST 窗 2024-01-02~2024-03-29 有 220 个 vol=0 键）。
    ///
    /// **本用例的作用 = 让"改口径"必须是一次有意识的动作**：先读到这里，再连带处理
    /// ① `sources.py` 装配层 ② 因子对拍 ③ OPSET 递增（历史因子报告失效）④ 老板裁决
    /// （`待拍板事项_20261014.md` 事项 B 的 (a)/(b)/(c)）。反过来说：**老板裁定改过滤时，
    /// 本用例与被钉住的 `unmodeled` 条目必须一起改**（改口径要留痕，不许静默）。
    ///
    /// 负例自证：给 A 股分支加上 ` AND d.vol > 0` ⇒ 本用例红。
    #[test]
    fn ashare_panel_bars_do_not_filter_zero_volume_pinned_by_parity_gate() {
        let sql = DataSource::Ashare.bars_sql();
        assert!(sql.contains("biz.day_adj"), "{sql}");
        for bad in ["vol > 0", "vol>0", "vol >= 1", "vol > 0.0"] {
            assert!(
                !sql.contains(bad),
                "A 股面板行集不得静默加 `{bad}`（C-01 口径钉，先读注释与待拍板事项 B）：{sql}"
            );
        }
        // 口径差必须**在报告里可见**：`unmodeled` 是本子系统唯一会进每份 alpha 报告的通道
        assert!(
            unmodeled_for(DataSource::Ashare)
                .iter()
                .any(|s| s.contains("vol=0")),
            "A 股 unmodeled 必须显式登记行集口径差（否则口径差再次静默）：{:?}",
            unmodeled_for(DataSource::Ashare)
        );
        // 对照：ETF 面板同源不过滤；期货也没有这条过滤（三源一致，防"只改一处"）
        for src in [DataSource::Etf, DataSource::Fut] {
            let s = src.bars_sql();
            assert!(!s.contains("vol > 0"), "{src:?} 行集口径应与 A 股一致：{s}");
        }
    }

    /// C-01：`vol<=0` 计数（口径差的可见读数）。缺失（NaN）不算，0 与脏负值都算。
    #[test]
    fn zero_volume_cells_are_counted_but_missing_are_not() {
        let (nd, nc) = (3usize, 2usize);
        let mut g = Grid::new(nd, nc); // 缺省全 NaN = 缺失
        g.set(0, 0, 0.0); // 停牌占位（vol=0）⇒ 计
        g.set(0, 1, 100.0); // 正常 ⇒ 不计
        g.set(1, 1, -1.0); // 脏值（vol<0，由 t5 护栏另判）⇒ 也计
        assert_eq!(count_zero_vol(&g), 2);
        assert_eq!(
            count_zero_vol(&Grid::new(nd, nc)),
            0,
            "全缺失 ⇒ 0（不许把缺失算成占位）"
        );
        // 反例：把判据写成 `v == 0.0` 就会漏掉脏负值 ⇒ 本断言钉住"非正"语义
        assert_ne!(count_zero_vol(&g), 1);
    }
}
