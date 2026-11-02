//! 期货撮合引擎（国内商品/金融期货）—— 2026-10-13 新增（期货域 阶段 3）。
//!
//! **与 A 股 `engine.rs`、加密 `engine_crypto.rs` 并列且互斥**，三条路径零共享规则代码
//! （只有 I/O 形态与 JSON 交付契约对齐）。会计口径**全部**委托给 `sim_core::pf_fut` /
//! `sim_core::fut` —— 引擎里**不许再写一遍**保证金/手续费公式，否则口径分裂立刻发生。
//!
//! ## 与加密引擎的逐条差异（写在这里，免得改一处忘一处）
//!
//! | 维度 | 期货（本模块） | 加密（engine_crypto） |
//! |:--|:--|:--|
//! | 数量 | **整手 `i64`**（`qty` 手 / `frac` 占可用资金） | `f64` size（6 位小数） |
//! | 保证金 | `名义 × 品种率`（**率随品种/合约变，由 `--specs` 给**） | `名义 / 杠杆` |
//! | 手续费 | **开/平昨/平今三档**，按手或按成交额万分之几 | maker/taker 两档 |
//! | 平仓批次 | **按 `trading_day` 分今/昨**逐批计费 | 不区分 |
//! | 资金费 | 无 | 每 8h |
//! | 换月 | **合约掉出 `in_universe` ⇒ 平旧仓**（记录 `action=roll`） | 无 |
//! | **换月价差** | **`roll_gap` 非 0 时按 `gap × lots × mult × dir` 记账**（2026-10-14 F-3；缺列/全 0/`--roll-cost off` ⇒ 逐位不变） | 无 |
//! | 滑点 | **按 tick 整数倍** | 按比例 |
//! | 强平 | 权益 < 持仓保证金 | 维持保证金档位 |
//!
//! ## 三条写死的口径（本域最贵的地方）
//!
//! 1. **交易日一律取 bars 的 `trading_day` 列**（夜盘归下一交易日由落地层算好）——
//!    缺列即 `bad_args` 拒跑，**绝不按 `time` 的自然日推**（错一天 = 前视一天，而行情判据全绿）。
//! 2. **`equity[日]` 用**当日最后一根 bar**的收盘计价**（加密域曾因用"次日首根"而日期标签整体前移，
//!    能跑、指标也像样，但按日期 join 基准就是前视）。实现方式：进入新交易日的**第一根 bar 之前**
//!    先按当前 marks 落上一日的权益。
//! 3. **平今/平昨按批次判定**（`sim_core::pf_fut::ClosePref`），缺档（上期所）会回传 `fee_approx`
//!    —— 消费方须把它写进 `unmodeled`，不许当成"已精确建模"。

use crate::engine::FillMode;
use duckdb::Connection;
use sim_core::fut::{self, FeeMode, FutSpec};
use sim_core::pf_fut::{ClosePref, PfFut};
use std::collections::HashMap;

/// 引擎配置（缺省值 = 保守可用；调用方按需覆盖）
#[derive(Debug, Clone)]
pub struct FutCfg {
    pub capital: f64,
    /// `frac` 决策缺省投入比例（占**可用资金**；作为**保证金**，不是名义额）
    pub size_fraction: f64,
    pub fill_mode: FillMode,
    /// 最多同时持仓标的数（0 = 不限）
    pub max_positions: usize,
    /// 滑点 = `slippage_ticks × price_tick`（缺省 1 跳；`--no-slippage` 置 0）
    pub slippage_ticks: f64,
    /// 平仓批次优先顺序（缺省平昨优先）
    pub close_pref: ClosePref,
    /// 强平开关（诊断用；缺省开）
    pub liquidation_enabled: bool,
    /// 换月/退市平仓（`in_universe=false` ⇒ 平旧仓）；缺省开
    pub roll_close: bool,
    /// **换月价差（展期价差）记账**（2026-10-14 缺陷单 F-3 ②）；缺省 **开**。
    ///
    /// 记的是"主力连续码在**拼接点**多出来的那笔价差"：连续码把 A 合约换成 B 合约的那一天，
    /// 序列收益 = `P_B(t)/P_A(t−1) − 1`，而真滚动持仓是 `P_B(t)/P_B(t−1) − 1`
    /// ⇒ 序列凭空多出 `gap := P_B(t−1) − P_A(t−1)`（口径与推导见装配层
    /// `apps\strategy\sources.py::_fut_roll_ctes` 的长注释）。
    ///
    /// **缺省开 = 把"假收益"改回真值**（缺省关会让所有连续码回测都偏高/偏低）。
    /// 关掉只有三种正当理由：① 与改这一列之前的 run 做**逐位对拍**；② `roll_gap` 列
    /// 缺失/全 0（此时开与关**逐位相同**，无需旗标）；③ 显式声明"不模拟展期价差"。
    /// 生效状态一律回显进 `unmodeled`（不许沉默）。
    pub roll_cost: bool,
}

impl Default for FutCfg {
    fn default() -> Self {
        FutCfg {
            capital: 10_000.0,
            size_fraction: 1.0,
            fill_mode: FillMode::NextOpen,
            max_positions: 0,
            slippage_ticks: 1.0,
            close_pref: ClosePref::PrevFirst,
            liquidation_enabled: true,
            roll_close: true,
            roll_cost: true,
        }
    }
}

#[derive(Debug, Clone)]
pub struct FutTrade {
    pub decision_time: String,
    pub symbol: String,
    pub time: String,
    pub trading_day: String,
    /// open / add / reduce / close / liquidation / roll
    pub action: String,
    /// long / short
    pub side: String,
    pub lots: i64,
    pub price: f64,
    pub fee: f64,
    /// 手续费用了近似档（平今缺档退回平昨）
    pub fee_approx: bool,
    /// 本笔走平今档
    pub close_today: bool,
    pub pnl: f64,
    pub note: String,
}

#[derive(Debug, Clone)]
pub struct FutReject {
    pub decision_time: String,
    pub symbol: String,
    pub side: String,
    pub reason: String,
}

/// 某交易日的持仓快照 —— **日级**：每个 `(trading_day, symbol)` 一行。
///
/// 为什么是日级而不是逐 bar（加密那版是逐 bar）：期货的口径天然按**交易日**
/// （夜盘归下一交易日），权益/保证金/浮盈都在**日切**用当日最后一根 bar 的收盘价算；
/// 逐 bar 输出在 `1m × 多标的 × 长区间` 下会爆量且没人看（加密域当年为此加过
/// 200 万行上限）。日级快照足以支撑 `manage()` 的持仓判断（换月/平今平昨/保证金）。
#[derive(Debug, Clone)]
pub struct FutPosSnap {
    pub trading_day: String,
    /// 该交易日**最后一根 bar 的时刻**（= 日结决策的可执行时刻）。
    ///
    /// 🔴 为什么必须带它：manage 层的决策 `time` 要能对上 bar 才会成交，而期货的收市
    /// 时刻**随品种与日/夜盘变化**（15:00 / 23:00 / 次日 02:30…）⇒ **没有任何固定
    /// offset 能把"交易日"变成可执行时刻**（A 股用 15:00、加密用 23:59:59 都可以，
    /// 期货不行）。所以由引擎把当日末根 bar 的时刻**如实**给出来。
    pub time: String,
    pub symbol: String,
    /// long / short
    pub side: String,
    pub lots: i64,
    /// 该交易日开的**今仓**手数（其余为昨仓）—— 分档判据在账本里按批次走，这里只作展示
    pub lots_today: i64,
    /// 加权平均开仓价（**报告口径**；成本口径用批次，见 `pf_fut`）
    pub entry_price: f64,
    /// 首个批次的开仓交易日（报告用，**不用于分档**）
    pub entry_trading_day: String,
    pub mark_price: f64,
    pub margin: f64,
    pub unrealized: f64,
}

/// 日切时对**全部持仓**各落一行；按 `symbol` 排序（输出确定，便于逐位复现）。
/// `last_time` = 该交易日最后一根 bar 的时刻（见 [`FutPosSnap::time`]）。
fn snap_positions(
    pf: &PfFut,
    day: &str,
    last_time: &str,
    marks: &HashMap<String, f64>,
) -> Vec<FutPosSnap> {
    let mut out: Vec<FutPosSnap> = pf
        .positions
        .iter()
        .map(|(sym, p)| {
            let mark = marks.get(sym).copied().unwrap_or(0.0);
            FutPosSnap {
                trading_day: day.to_string(),
                time: last_time.to_string(),
                symbol: sym.clone(),
                side: if p.dir > 0 {
                    "long".into()
                } else {
                    "short".into()
                },
                lots: p.total_lots(),
                lots_today: p.lots_on(day),
                entry_price: p.avg_entry(),
                entry_trading_day: p.first_day(),
                mark_price: mark,
                margin: sim_core::fut::margin_required(mark, p.total_lots(), &p.spec),
                unrealized: sim_core::fut::unrealized(
                    p.avg_entry(),
                    mark,
                    p.total_lots(),
                    p.dir,
                    p.spec.multiplier,
                ),
            }
        })
        .collect();
    out.sort_by(|a, b| a.symbol.cmp(&b.symbol));
    out
}

/// A7（2026-10-21 审查）：统计"权益里有多少 (标的×日) 用的是**往日**标记价"。
///
/// 契约：`mark_day[sym] != day` 且该标的**当前有持仓** ⇒ 该标的这一天的市值是沿用的。
fn count_carried(
    pf: &sim_core::pf_fut::PfFut,
    mark_day: &HashMap<String, String>,
    day: &str,
) -> usize {
    pf.positions
        .keys()
        .filter(|sym| pf.positions[*sym].total_lots() != 0)
        .filter(|sym| mark_day.get(*sym).map(|d| d.as_str()) != Some(day))
        .count()
}

#[derive(Debug)]
pub struct FutSummary {
    pub trades: Vec<FutTrade>,
    pub rejects: Vec<FutReject>,
    /// 交易日级 `(trading_day, 现金, 权益, 占用保证金, 浮盈)` —— **当日收盘计价**
    pub equity: Vec<(String, f64, f64, f64, f64)>,
    /// 交易日级持仓快照（`(trading_day, symbol)` 唯一）—— `--emit-state` 的 positions 来源
    pub positions: Vec<FutPosSnap>,
    /// `(交易交易日, 该日末根 bar 时刻)` —— `--emit-state` 的 equity 行要带 `time`，
    /// 因为**空仓日没有 positions 行**、manage 无法从快照里拿到可执行时刻。
    pub day_last_time: Vec<(String, String)>,
    pub decisions_total: usize,
    /// `action="hold"` 行数（显式无操作）；`decisions_total + holds_total` = 决策文件行数
    pub holds_total: usize,
    pub cash_final: f64,
    pub fees_total: f64,
    pub realized_pnl: f64,
    pub liquidations: usize,
    /// **权益按陈旧收盘 mark 的 (标的×交易日) 次数**（A7，2026-10-21 审查）。
    /// A 股侧同名计数器 `equity_carry_days` 早有（`equity.rs` 的 mark-to-last）；期货此前**没有**
    /// ⇒ 某合约当日无 bar（停牌/缺数据/已到期）时标记价沿用往日收盘，曲线被"冻结"却**看不见**，
    /// 读报告的人会把冻结段当成"波动很小"。0 = 全程新鲜（旧 run 无此键，属加法字段）。
    pub equity_carry_days: usize,
    pub open_positions: usize,
    /// 收盘时仍持仓的合约（报告用）
    pub open_symbols: Vec<String>,
    /// **换月价差已记掉的总成本**（`roll_gap × lots × multiplier × sign(持仓)` 求和；
    /// 正 = 从权益里扣掉，负 = 反向展期反而增收）。会计恒等式：
    /// `cash = capital + realized − fees − roll_cost_total`（见 `run()` 里的记账处）。
    pub roll_cost_total: f64,
    /// bars 里 `roll_gap ≠ 0` 的**换月事件数**（按 `(标的, 交易日)` 去重 —— 一个换月日
    /// 在 1m/5m 下有很多根 bar，但只该记一次账）
    pub roll_events: usize,
    /// 其中**真的落在持仓上**、因此记了账的次数（无持仓的换月 = 0 元）
    pub roll_charged: usize,
    /// **组合级敞口 / 保证金占用**（2026-11-02 交易口径统一，与 A 股/加密同一个类型）。
    /// 采样 = **每个交易日收盘**一次（与 `equity` 同源，分母严格同一个数）；
    /// 期货没有「整数杠杆」字段 —— 杠杆由合约保证金率决定（`1 / margin_rate`）。
    pub book: sim_core::book::BookSeries,
    /// **未建模清单**（口径近似必须显式回显，不许沉默）
    pub unmodeled: Vec<String>,
}

/// 一行 bars（期货版：比 A 股/加密多 `trading_day`，可选 `in_universe`，可选 `is_main`）
#[derive(Debug, Clone)]
struct FutBar {
    symbol: String,
    time: String,
    trading_day: String,
    open: f64,
    high: f64,
    low: f64,
    close: f64,
    vol: f64,
    in_universe: bool,
    /// **主力标记**（2026-10-13 接续轮新增，可选列）。
    /// `None` = bars 没这列 ⇒ 换月判定**回退旧口径**（按 `in_universe`），行为逐位不变。
    /// 起因：真库换月当天旧主力立刻变**次主力** ⇒ `in_universe` 仍 True ⇒ 旧口径的换月
    /// **一次都不触发**（实测 PB 20261014）—— 装配器现已输出本列，见 `sources.materialize_bars_fut`。
    is_main: Option<bool>,
    /// **换月价差**（2026-10-14 F-3，可选列）：装配层在连续码的**拼接点**那一根 bar 上给出
    /// `新码(t−1) − 旧码(t−1)` 的日末价差；其余 bar 恒 0，真实合约恒 0。
    /// 缺列 ⇒ 恒 0 ⇒ 引擎行为与加这一列之前**逐位相同**（见 `FutCfg::roll_cost`）。
    roll_gap: f64,
}

/// 一条决策
#[derive(Debug, Clone)]
struct FutDecision {
    time: String,
    action: String,
    qty: Option<i64>,
    frac: Option<f64>,
    reduce_only: bool,
    step: i64,
}

/// 品种/合约规格表：`symbol → FutSpec`
pub type SpecTable = HashMap<String, FutSpec>;

/// 引擎自己的读取层（**不复用 `input.rs::Store`** —— 期货要 `trading_day`/`in_universe`，
/// 且"混价/契约串线"在跨域共用读取层时最难发现；宁可贵一点换独立性）。
#[derive(Debug)]
pub struct FutStore {
    bars: HashMap<String, Vec<FutBar>>,
    decisions: HashMap<String, Vec<FutDecision>>,
    pub specs: SpecTable,
    /// bars 是否带 `in_universe` 列（构造时探测；供 `unmodeled` 提示用）
    pub universe_col: bool,
    /// bars 是否带 `is_main` 列（2026-10-13 接续轮新增；缺列 ⇒ 换月回退旧口径）
    pub main_col: bool,
    /// bars 是否带 `roll_gap` 列（2026-10-14 F-3 新增；缺列 ⇒ 换月价差恒 0）
    pub roll_col: bool,
}

fn harden(con: &Connection) {
    // 与 pool.rs::harden() 同规矩：本机坏代理下 icu autoload 会无限挂死
    for s in [
        "SET autoinstall_known_extensions=false",
        "SET autoload_known_extensions=false",
    ] {
        let _ = con.execute(s, []);
    }
}

fn q(path: &str) -> String {
    path.replace('\\', "/").replace('\'', "''")
}

impl FutStore {
    /// 打开 bars（parquet）+ decisions（parquet）+ 规格表（parquet 或 csv）
    pub fn open(bars: &str, decisions: &str, specs: &str) -> Result<FutStore, String> {
        for (name, p) in [
            ("--bars", bars),
            ("--decisions", decisions),
            ("--specs", specs),
        ] {
            if !std::path::Path::new(p).exists() {
                return Err(format!("bad_args: {name} 路径不存在：{p}"));
            }
        }
        let con = Connection::open_in_memory().map_err(|e| format!("error: {e}"))?;
        harden(&con);
        let src = |p: &str| -> String {
            let lower = p.to_ascii_lowercase();
            if lower.ends_with(".csv") {
                format!("read_csv_auto('{}')", q(p))
            } else {
                format!("read_parquet('{}')", q(p))
            }
        };
        con.execute(&format!("CREATE VIEW b AS SELECT * FROM {}", src(bars)), [])
            .map_err(|e| format!("error: bars 读取失败：{e}"))?;
        con.execute(
            &format!("CREATE VIEW d AS SELECT * FROM {}", src(decisions)),
            [],
        )
        .map_err(|e| format!("error: decisions 读取失败：{e}"))?;
        con.execute(
            &format!("CREATE VIEW s AS SELECT * FROM {}", src(specs)),
            [],
        )
        .map_err(|e| format!("error: specs 读取失败：{e}"))?;

        let cols = |view: &str| -> Result<Vec<String>, String> {
            let mut stmt = con
                .prepare(&format!(
                    "SELECT group_concat(column_name) FROM (DESCRIBE {view})"
                ))
                .map_err(|e| format!("error: {e}"))?;
            let mut rows = stmt.query([]).map_err(|e| format!("error: {e}"))?;
            Ok(rows
                .next()
                .map_err(|e| format!("error: {e}"))?
                .map(|r| r.get::<_, String>(0).unwrap_or_default())
                .unwrap_or_default()
                .split(',')
                .map(|x| x.trim().to_string())
                .collect())
        };
        let bcols = cols("b")?;
        let need = [
            "ts_code",
            "time",
            "open",
            "high",
            "low",
            "close",
            "trading_day",
        ];
        let missing: Vec<&str> = need
            .iter()
            .copied()
            .filter(|c| !bcols.iter().any(|x| x == c))
            .collect();
        if !missing.is_empty() {
            return Err(format!(
                "bad_args: bars 缺必需列 {missing:?}（实际 {bcols:?}）。\
                 ⚠️ `trading_day` 是期货域的**硬要求**：夜盘归下一交易日，缺它就只能按自然日推 \
                 = 错一天 = 前视一天。请在装配阶段由 `fut_kline.trading_day` 带出来。"
            ));
        }
        let universe_col = bcols.iter().any(|x| x == "in_universe");
        let main_col = bcols.iter().any(|x| x == "is_main");
        let roll_col = bcols.iter().any(|x| x == "roll_gap");
        let mut vcol = String::new();
        if universe_col {
            vcol.push_str(", in_universe");
        }
        if main_col {
            vcol.push_str(", is_main");
        }
        if roll_col {
            vcol.push_str(", roll_gap");
        }
        let uni_ix = if universe_col { Some(8) } else { None };
        let main_ix = if main_col {
            Some(8 + usize::from(universe_col))
        } else {
            None
        };
        // ⚠️ 索引必须与上面 `vcol` 的**追加顺序**严格一致（uni → main → roll）
        let roll_ix = if roll_col {
            Some(8 + usize::from(universe_col) + usize::from(main_col))
        } else {
            None
        };

        // ① bars
        let mut bars: HashMap<String, Vec<FutBar>> = HashMap::new();
        {
            let sql = format!(
                "SELECT ts_code, CAST(time AS VARCHAR), CAST(trading_day AS VARCHAR), \
                        open, high, low, close, COALESCE(vol, 0) {vcol} \
                 FROM b ORDER BY ts_code, time"
            );
            let mut stmt = con.prepare(&sql).map_err(|e| format!("error: {e}"))?;
            let mut rows = stmt.query([]).map_err(|e| format!("error: {e}"))?;
            while let Some(r) = rows.next().map_err(|e| format!("error: {e}"))? {
                let sym: String = r.get(0).map_err(|e| format!("error: {e}"))?;
                let bar = FutBar {
                    symbol: sym.clone(),
                    time: r.get(1).map_err(|e| format!("error: {e}"))?,
                    trading_day: r.get(2).map_err(|e| format!("error: {e}"))?,
                    open: r.get(3).map_err(|e| format!("error: {e}"))?,
                    high: r.get(4).map_err(|e| format!("error: {e}"))?,
                    low: r.get(5).map_err(|e| format!("error: {e}"))?,
                    close: r.get(6).map_err(|e| format!("error: {e}"))?,
                    vol: r.get(7).map_err(|e| format!("error: {e}"))?,
                    in_universe: match uni_ix {
                        Some(i) => r
                            .get::<_, Option<bool>>(i)
                            .unwrap_or(Some(true))
                            .unwrap_or(true),
                        None => true,
                    },
                    is_main: match main_ix {
                        Some(i) => r.get::<_, Option<bool>>(i).unwrap_or(None),
                        None => None,
                    },
                    // 缺列 / NULL ⇒ 0.0（= 不记账 ⇒ 与加这一列之前逐位相同）
                    roll_gap: match roll_ix {
                        Some(i) => r.get::<_, Option<f64>>(i).unwrap_or(None).unwrap_or(0.0),
                        None => 0.0,
                    },
                };
                bars.entry(sym).or_default().push(bar);
            }
        }
        if bars.is_empty() {
            return Err("error: bars 无数据".into());
        }

        // ② decisions（按 action 值域 fail-closed：未知 action 直接拒，不许当 buy —— 加密域踩过）
        let dcols = cols("d")?;
        // 🔴 **决策能力列消费矩阵**（DEF-20261026-08，2026-10-26）：
        //    本引擎的 `FutDecision` 只有 5 字段（time/action/qty/frac/reduce_only/step），
        //    **不读 `weight`/`leverage`/`close_frac`**。原先这三列出现时**静默丢弃**
        //    ⇒ 仓位按 `qty`/`frac`/`size_fraction` 另算，而报告一切正常（假读数）。
        //    现在一律 `bad_args`（矩阵本体在 `input::DECISION_FIELD_SPECS`，三域共用一份）。
        //    实测（2026-10-26 探针）：存量期货 `decisions_final.parquet` 都不带这三列 ⇒ 零误伤。
        let present: Vec<&str> = dcols.iter().map(|s| s.as_str()).collect();
        // 🔴 **decisions 列白名单**（DEF-20261026-20）：契约外的列（`stop_loss` 之类）⇒ `bad_args`，
        //    与下面那条「能力列消费矩阵」是**两套独立判据**（开放集合 vs 封闭集合）。
        crate::input::check_decision_contract_columns(&dcols)?;
        crate::input::check_decision_columns(crate::input::DecisionDomain::Fut, &present)?;
        let opt = |name: &str, ty: &str| -> String {
            if dcols.iter().any(|x| x == name) {
                format!("CAST({name} AS {ty})")
            } else {
                format!("CAST(NULL AS {ty})")
            }
        };
        let mut decisions: HashMap<String, Vec<FutDecision>> = HashMap::new();
        {
            let sql = format!(
                "SELECT ts_code, CAST(time AS VARCHAR) t, CAST(action AS VARCHAR) a, \
                        {} AS qty, {} AS frac, {} AS reduce_only, {} AS step \
                 FROM d ORDER BY ts_code, t, step",
                opt("qty", "BIGINT"),
                opt("frac", "DOUBLE"),
                opt("reduce_only", "BOOLEAN"),
                opt("step", "BIGINT"),
            );
            // ⚠️ 同时刻决策的执行顺序**只能按 `step`**（框架专为此设的列）：
            // 首版写 `ORDER BY ts_code, t, qty` ⇒ 手数小的先执行，同刻的
            // 「先平后开/多腿」顺序被打乱（实测把一条 sell 5 + 一条 sell 1 的执行结果换了位）。
            let mut stmt = con.prepare(&sql).map_err(|e| format!("error: {e}"))?;
            let mut rows = stmt.query([]).map_err(|e| format!("error: {e}"))?;
            while let Some(r) = rows.next().map_err(|e| format!("error: {e}"))? {
                let sym: String = r.get(0).map_err(|e| format!("error: {e}"))?;
                let action: String = r.get(2).map_err(|e| format!("error: {e}"))?;
                if !matches!(action.as_str(), "buy" | "sell" | "hold") {
                    return Err(format!(
                        "bad_args: 未知 action {action:?}（symbol={sym}）。\
                         期货域只认 buy/sell/hold —— 未知动作一律拒跑，**不许当 buy**（加密域踩过）。"
                    ));
                }
                let d = FutDecision {
                    time: r.get(1).map_err(|e| format!("error: {e}"))?,
                    action,
                    qty: r.get::<_, Option<i64>>(3).unwrap_or(None),
                    frac: r.get::<_, Option<f64>>(4).unwrap_or(None),
                    reduce_only: r.get::<_, Option<bool>>(5).unwrap_or(None).unwrap_or(false),
                    step: r.get::<_, Option<i64>>(6).unwrap_or(None).unwrap_or(0),
                };
                decisions.entry(sym).or_default().push(d);
            }
        }

        // ③ 规格表
        let mut specs = SpecTable::new();
        {
            let mut stmt = con
                .prepare(
                    "SELECT CAST(symbol AS VARCHAR), CAST(multiplier AS DOUBLE), \
                            CAST(price_tick AS DOUBLE), CAST(margin_rate AS DOUBLE), \
                            CAST(fee_open AS DOUBLE), CAST(fee_close AS DOUBLE), \
                            CAST(fee_close_today AS DOUBLE), CAST(fee_mode AS VARCHAR) \
                     FROM s ORDER BY 1",
                )
                .map_err(|e| format!("error: specs 列不符（需 symbol/multiplier/price_tick/margin_rate/fee_open/fee_close/fee_close_today/fee_mode）：{e}"))?;
            let mut rows = stmt.query([]).map_err(|e| format!("error: {e}"))?;
            while let Some(r) = rows.next().map_err(|e| format!("error: {e}"))? {
                let sym: String = r.get(0).map_err(|e| format!("error: {e}"))?;
                let mode_s: String = r.get(7).map_err(|e| format!("error: {e}"))?;
                let fee_mode = FeeMode::parse(&mode_s).ok_or_else(|| {
                    format!(
                        "bad_args: {sym} 的 fee_mode={mode_s:?} 无法识别（只认 by_lot|by_amount）"
                    )
                })?;
                // 🔴 **费率 NULL 必须在引擎侧也给出可读的 bad_args**（2026-10-13 接续轮）：
                // 原先用非 `Option` 的 `r.get::<f64>` 读 `fee_open`/`fee_close` ⇒ NULL 时报的是
                // **duckdb 底层错误** `Invalid column type Null at index: 4, name:
                // CAST(fee_open AS "DOUBLE")` + **rc=3（内部错误）**，读的人根本看不出
                // "缺手续费率、去补 `fut_variety`"（本仓反复吃过的"报错指向错方向"）。
                // 装配器守卫已同步收紧（`_SPEC_GAP_SQL` 对 by_lot/by_amount 都判），
                // 这里是**纵深防御**：引擎也被测试与其它调用方直接调用。
                let fee_open: f64 = r
                    .get::<_, Option<f64>>(4)
                    .map_err(|e| format!("error: {sym} 读 fee_open 失败: {e}"))?
                    .ok_or_else(|| fee_gap_msg(&sym, "fee_open", "手续费率"))?;
                let fee_close: f64 = r
                    .get::<_, Option<f64>>(5)
                    .map_err(|e| format!("error: {sym} 读 fee_close 失败: {e}"))?
                    .ok_or_else(|| fee_gap_msg(&sym, "fee_close", "手续费率（平昨档）"))?;
                let spec = FutSpec::new(
                    r.get(1).map_err(|e| format!("error: {e}"))?,
                    r.get(2).map_err(|e| format!("error: {e}"))?,
                    r.get(3).map_err(|e| format!("error: {e}"))?,
                    fee_open,
                    fee_close,
                    r.get::<_, Option<f64>>(6).unwrap_or(None),
                    fee_mode,
                );
                if !spec.is_valid() {
                    return Err(format!(
                        "bad_args: {sym} 的规格非法（乘数/tick/保证金率/手续费）"
                    ));
                }
                specs.insert(sym, spec);
            }
        }
        if specs.is_empty() {
            return Err(
                "bad_args: --specs 无有效规格（期货没有保证金/手续费就算不出任何结论）".into(),
            );
        }

        // 决策标的必须有规格，否则 fail-closed（不许按 0 费率跑）
        let miss: Vec<String> = decisions
            .keys()
            .filter(|k| !specs.contains_key(*k))
            .cloned()
            .collect();
        if !miss.is_empty() {
            return Err(format!(
                "bad_args: 以下决策标的在 --specs 里没有规格：{miss:?} —— \
                 缺规格时保证金/手续费只能猜，直接拒跑（fail-closed）。"
            ));
        }

        Ok(FutStore {
            bars,
            decisions,
            specs,
            universe_col,
            main_col,
            roll_col,
        })
    }

    /// **真决策条数**（供 `stats.decisions`）：**排除 `action="hold"`**。
    ///
    /// 🔴 2026-10-13 修：此前把**所有**行都算成决策 —— 而框架在目标方向协议下
    /// 每根 bar 都落一行（`hold` = 显式无操作）。实测一笔真实回测里
    /// `decisions=2007`（= bars 行数）而真决策只有 **190** 条 ⇒ 读产物的人会以为
    /// "1779 条决策凭空消失"，把排查方向引到执行链路上（我本人就这么绕过一圈）。
    /// `hold` 数另用 `holds_total()` 报，两个数都可见。
    pub fn decisions_total(&self) -> usize {
        self.decisions
            .values()
            .map(|v| v.iter().filter(|d| d.action != "hold").count())
            .sum()
    }

    /// `action="hold"`（显式无操作）的条数 —— 与 `decisions_total` 互补，
    /// 两者之和 = 决策文件行数。
    pub fn holds_total(&self) -> usize {
        self.decisions
            .values()
            .map(|v| v.iter().filter(|d| d.action == "hold").count())
            .sum()
    }

    /// 决策标的清单（排序；供 `stats.codes`）
    pub fn codes(&self) -> Vec<String> {
        let mut v: Vec<String> = self.decisions.keys().cloned().collect();
        v.sort();
        v
    }
}

/// 跑一次期货回测（纯函数式：只读 store，产出 summary；落盘由调用方负责）
pub fn run(store: &FutStore, cfg: &FutCfg) -> Result<FutSummary, String> {
    let mut pf = PfFut::new(cfg.capital);
    let mut trades: Vec<FutTrade> = Vec::new();
    let mut rejects: Vec<FutReject> = Vec::new();
    let mut equity: Vec<(String, f64, f64, f64, f64)> = Vec::new();
    // 组合级敞口 / 保证金占用（2026-11-02 交易口径统一 P5）：交易日级采样
    let mut book = sim_core::book::BookSeries::default();
    let mut positions: Vec<FutPosSnap> = Vec::new();
    let mut day_last_time: Vec<(String, String)> = Vec::new();
    let mut marks: HashMap<String, f64> = HashMap::new();
    let mut liquidations = 0usize;
    // 换月价差（F-3）：`roll_cost_total` = 已记掉的总额；`roll_events` = 换月事件数
    // （按 (标的, 交易日) 去重）；`roll_charged` = 其中真有持仓、因而记了账的次数。
    let mut roll_cost_total = 0.0_f64;
    let mut roll_events = 0usize;
    let mut roll_charged = 0usize;
    //: 已记账的 `(标的, 交易日)` —— **一天只记一次**：1m/5m 下一个换月日有几十~几百根 bar
    //: （装配层把 `roll_gap` 落在该交易日的**每一根** bar 上），逐根记就是几十倍假成本。
    let mut roll_done: std::collections::HashSet<(String, String)> =
        std::collections::HashSet::new();

    // 把 (symbol, bar_index) 展平成按时间排序的事件流
    let mut events: Vec<(String, usize)> = Vec::new();
    for (sym, bars) in store.bars.iter() {
        for i in 0..bars.len() {
            events.push((sym.clone(), i));
        }
    }
    events.sort_by(|a, b| {
        let ta = &store.bars[&a.0][a.1];
        let tb = &store.bars[&b.0][b.1];
        (ta.time.as_str(), ta.symbol.as_str()).cmp(&(tb.time.as_str(), tb.symbol.as_str()))
    });

    let mut cur_day = String::new();
    //: 上一根已处理 bar 的时刻 —— 日切时它正是**上一交易日的末根 bar**（事件按时间排序）
    let mut prev_time = String::new();
    let mut dptr: HashMap<String, usize> = HashMap::new();
    // A7：`(symbol, 该标的最近一根 bar 的交易日)` —— 判"当日无 bar、标记价沿用了往日"
    let mut mark_day: HashMap<String, String> = HashMap::new();
    let mut equity_carry_days = 0usize;

    for (sym, bi) in events {
        let bar = &store.bars[&sym][bi];
        let spec = *store
            .specs
            .get(&sym)
            .ok_or_else(|| format!("error: {sym} 缺规格（应在 open 阶段拦下）"))?;

        // A7：记录"该标的最近一次 mark 用的是哪一天的 bar"
        mark_day.insert(sym.clone(), bar.trading_day.clone());
        // ① 日切：**先按当日最后一根 bar 的 marks 落上一天权益**（不是次日首根 —— 加密域前视 bug）
        if bar.trading_day != cur_day {
            if !cur_day.is_empty() {
                equity_carry_days += count_carried(&pf, &mark_day, &cur_day);
                let eq = pf.equity(&marks);
                // A5（2026-10-21 审查）：**不许 `unwrap_or(0.0)`** —— 口径层返回 Err
                //（规格缺失/价格非法）时会被静默当"保证金占用 0"，于是资金检查放行、
                //报告里的保证金也是 0（假松 + 假数字）。改为 fail-closed 传上去。
                let mg = pf.margin_required(&marks).map_err(|e| {
                    format!("error: 日切保证金计算失败（持仓规格/标记价异常）: {e}")
                })?;
                equity.push((cur_day.clone(), pf.cash, eq, mg, eq - pf.cash));
                // 组合级敞口（2026-11-02 交易口径统一）：名义 = Σ|手数 × 乘数 × 收盘价|；
                // 保证金 = `mg`（与权益同源，fail-closed 已在上一步）。
                book.observe(
                    &cur_day,
                    eq,
                    book_gross(&pf, &marks),
                    mg,
                    pf.positions.len(),
                );
                // 同一次日切落**持仓快照**（与权益同源同价 ⇒ 两者必然自洽）；
                // `prev_time` = 上一交易日的末根 bar（本 bar 已属新交易日）
                let mut snaps = snap_positions(&pf, &cur_day, &prev_time, &marks);
                positions.append(&mut snaps);
                day_last_time.push((cur_day.clone(), prev_time.clone()));
            }
            cur_day = bar.trading_day.clone();
        }
        prev_time = bar.time.clone();

        // ②′ **换月价差记账**（2026-10-14 缺陷单 F-3 ②）：连续码的拼接点那一天，
        //     序列收益里混进了 `gap = 新码(t−1) − 旧码(t−1)`（推导见装配层
        //     `sources._fut_roll_ctes` 的长注释）。缺口口径 =「**带进来的**手数 × 乘数 × 方向」：
        //       cost = roll_gap × lots × multiplier × dir     （dir: 多 +1 / 空 −1）
        //     方向推导（**符号必须自己推，不能凭感觉**）：拼接日 t 上
        //       · 序列给多仓的收益 = P_B(t) − P_A(t−1)；真滚动持仓 = P_B(t) − P_B(t−1)
        //         ⇒ 序列**多给** `P_B(t−1) − P_A(t−1) = gap` ⇒ 多仓要**扣** `gap`。
        //       · 空仓符号相反（序列少给 `gap` ⇒ 要**加**回来）⇒ 统一写成 `× dir`。
        //     ①**必须在任何成交之前**记：本 bar 上若发生平仓/换月平仓，那笔成交价已经是
        //       新码的价（`avg_entry` 是旧码的价），价差会在成交里被**实现掉** ⇒ 记账晚了
        //       就只剩 0 手（第一版就是这么错的：先平仓再记 ⇒ 永远记 0）。
        //     ②**一个换月日只记一次**：装配层把 `roll_gap` 落在该交易日**每一根** bar 上
        //       （1m/5m 下几十~几百根），逐根记 = 几十倍假成本。
        //     ③ 无持仓 / `roll_gap = 0` / 缺列 / `--roll-cost off` ⇒ **一分钱都不动**
        //       （`cash` 不变 ⇒ 成交、权益、绩效与改动前**逐位相同**，这是硬约束）。
        if bar.roll_gap != 0.0 {
            let key = (sym.clone(), bar.trading_day.clone());
            if roll_done.insert(key) {
                roll_events += 1;
                if cfg.roll_cost
                    && let Some(p) = pf.positions.get(&sym)
                {
                    let lots = p.total_lots();
                    let cost = bar.roll_gap * lots as f64 * spec.multiplier * p.dir as f64;
                    pf.cash -= cost;
                    roll_cost_total += cost;
                    roll_charged += 1;
                }
            }
        }

        // ② 换月/退市：合约**掉出主力**且仍有仓 ⇒ 以本 bar 开盘平掉（记 action=roll）
        //    🔴 判据 = `is_main`（有该列时）；缺列回退 `in_universe`（旧口径，行为逐位不变）。
        //    为什么不能只用 `in_universe`：装配器把它定义为**主力∪次主力**，而真库换月当天
        //    旧主力**立刻变次主力**（实测 PB 20261014）⇒ 旧口径的换月**在真数据上永不触发**。
        let left_main = match bar.is_main {
            Some(m) => !m,
            None => !bar.in_universe,
        };
        if cfg.roll_close && left_main && pf.positions.contains_key(&sym) {
            let lots = pf.positions[&sym].total_lots();
            let dir = pf.positions[&sym].dir;
            let before = pf.trades.len();
            pf.close(&sym, lots, bar.open, &bar.trading_day, cfg.close_pref)?;
            for t in &pf.trades[before..] {
                trades.push(FutTrade {
                    decision_time: String::new(),
                    symbol: sym.clone(),
                    time: bar.time.clone(),
                    trading_day: bar.trading_day.clone(),
                    action: "roll".into(),
                    side: if dir > 0 {
                        "long".into()
                    } else {
                        "short".into()
                    },
                    lots: t.lots,
                    price: t.price,
                    fee: t.fee,
                    fee_approx: t.fee_approx,
                    close_today: t.close_today,
                    pnl: t.pnl,
                    note: match bar.is_main {
                        Some(_) => "合约掉出**主力**（`is_main` 落下）⇒ 换月平仓".into(),
                        None => "合约掉出 in_universe ⇒ 换月平仓（旧口径；bars 无 is_main 列）"
                            .to_string(),
                    },
                });
            }
        }

        // ③ 撮合本 bar 上应当执行的决策
        let idx = dptr.entry(sym.clone()).or_insert(0);
        let ds = store.decisions.get(&sym);
        if let Some(ds) = ds {
            while *idx < ds.len() {
                let d = &ds[*idx];
                let exec_here = match cfg.fill_mode {
                    FillMode::NextOpen | FillMode::NextClose => d.time.as_str() < bar.time.as_str(),
                    FillMode::Close => d.time == bar.time,
                };
                if !exec_here {
                    if d.time.as_str() >= bar.time.as_str() {
                        // `>` 未来决策；`==` **本 bar 刚产生的决策** —— NextOpen/NextClose
                        // 要等它的**下一根**才成交，所以这里必须**留住**（`break`）。
                        // 🔴 首版写成 `>` 才 break、`==` 走"过期丢弃" ⇒ **所有决策在产生的那根
                        // bar 就被吃掉**，回测 0 笔成交（本文件的单日手算对拍当场抓到）。
                        break;
                    }
                    // 只剩 `Close` 模式：决策时刻已过、而该合约**没有对应 bar**
                    //（未上市/已到期/缺数据）⇒ 必须显式记一笔拒单。此前是**静默丢弃**：
                    // 交易数少了几笔而没有任何信号，排查时会一路怀疑到策略逻辑上
                    //（加密域"孤儿仓位"的同族问题）。
                    rejects.push(FutReject {
                        decision_time: d.time.clone(),
                        symbol: sym.clone(),
                        side: d.action.clone(),
                        reason: format!(
                            "决策时刻 {t} 在该合约无 bar（未上市/已到期/缺数据）⇒ 丢弃（step={}）",
                            d.step,
                            t = d.time
                        ),
                    });
                    *idx += 1;
                    continue;
                }
                // 涨跌停封板/停牌：该 bar 无成交量 ⇒ 成交不了（期货这一条**必须**建模：
                // 板上一字未开时 vol=0，而价格看着"可以成交"）
                if bar.vol <= 0.0 {
                    rejects.push(FutReject {
                        decision_time: d.time.clone(),
                        symbol: sym.clone(),
                        side: d.action.clone(),
                        reason: format!(
                            "该 bar 无成交（vol={}）⇒ 疑涨跌停封板/停牌，拒单（step={}）",
                            bar.vol, d.step
                        ),
                    });
                    *idx += 1;
                    continue;
                }
                // 不可能 bar（开/收 落在 [low, high] 之外）⇒ 数据坏，拒单而不是照价撮合
                let px_check = match cfg.fill_mode {
                    FillMode::NextOpen => bar.open,
                    FillMode::NextClose | FillMode::Close => bar.close,
                };
                if px_check < bar.low - 1e-9 || px_check > bar.high + 1e-9 {
                    rejects.push(FutReject {
                        decision_time: d.time.clone(),
                        symbol: sym.clone(),
                        side: d.action.clone(),
                        reason: format!(
                            "不可能 bar：成交价 {px_check} 不在 [low={}, high={}] 内 ⇒ 拒单",
                            bar.low, bar.high
                        ),
                    });
                    *idx += 1;
                    continue;
                }
                let px_raw = match cfg.fill_mode {
                    FillMode::NextOpen => bar.open,
                    FillMode::NextClose | FillMode::Close => bar.close,
                };
                exec_decision(
                    &mut pf,
                    &mut trades,
                    &mut rejects,
                    cfg,
                    &sym,
                    d,
                    px_raw,
                    &bar.trading_day,
                    &bar.time,
                    &marks,
                    &mut liquidations,
                    spec,
                )?;
                *idx += 1;
                if cfg.fill_mode == FillMode::Close {
                    break;
                }
            }
        }

        // ④ 更新标记价（**用本 bar 收盘**）
        marks.insert(sym.clone(), bar.close);

        // ⑤ 强平复查（权益 < 持仓保证金 ⇒ 全平）
        if cfg.liquidation_enabled && !pf.positions.is_empty() {
            let need_liquidate = pf.margin_call(&marks).unwrap_or(false);
            if need_liquidate {
                let before = trades.len();
                let (n, _) = pf.liquidate_all(&marks, &bar.trading_day)?;
                liquidations += n;
                for t in pf.trades[before..].iter() {
                    trades.push(FutTrade {
                        decision_time: String::new(),
                        symbol: t.symbol.clone(),
                        time: bar.time.clone(),
                        trading_day: bar.trading_day.clone(),
                        action: "liquidation".into(),
                        side: if t.dir > 0 {
                            "long".into()
                        } else {
                            "short".into()
                        },
                        lots: t.lots,
                        price: t.price,
                        fee: t.fee,
                        fee_approx: t.fee_approx,
                        close_today: t.close_today,
                        pnl: t.pnl,
                        note: format!("强平：权益 {:.2} < 所需保证金", pf.equity(&marks)),
                    });
                }
                // 🔴 **输出顺序必须钉死**（2026-10-14 实测，非本轮引入的缺陷）：`pf.liquidate_all`
                // 逐标的遍历的是 `HashMap` ⇒ **同一天的强平成交顺序随进程而变**。实测三次同配置
                // 运行：`trades` 数组顺序不同 / **多重集相同** / 绩效逐位相同 ⇒ 产物 `trades.json`
                // 逐字节不可复现（"复现"纪律与"逐位对拍"判据全被它削弱）。
                // 这里按 `(symbol, lots, price)` 排序把顺序钉死：**只改输出顺序，不改任何金额**
                // （手续费/已实现盈亏/权益在 `PfFut` 内都是求和，与顺序无关）。
                let after = trades.len();
                trades[before..after].sort_by(|a, b| {
                    a.symbol
                        .cmp(&b.symbol)
                        .then(a.lots.cmp(&b.lots))
                        .then(a.price.total_cmp(&b.price))
                });
            }
        }
    }
    // 🔴 A4（2026-10-21 审查）：**收尾扫残留决策** —— 修前这些决策既不成交也不进 rejects
    //    （"静默丢单"：交易数比策略想发的少几笔，排查会一路怀疑到策略逻辑上）。
    //    两类分开报：① 该合约本窗**没有任何 bar**（数据/区间问题）② 决策晚于末根 bar（区间末端）。
    for (sym, ds) in store.decisions.iter() {
        let seen = dptr.get(sym).copied().unwrap_or(0);
        let has_bar = store.bars.contains_key(sym);
        for d in ds.iter().skip(seen) {
            rejects.push(FutReject {
                decision_time: d.time.clone(),
                symbol: sym.clone(),
                side: d.action.clone(),
                reason: if has_bar {
                    format!(
                        "决策时刻 {t} 晚于该合约本窗末根 bar ⇒ 未成交（区间末端/数据缺口；step={s}）",
                        t = d.time,
                        s = d.step
                    )
                } else {
                    "该合约本窗没有任何 bar（未上市/已到期/数据缺口）⇒ 未成交".to_string()
                },
            });
        }
    }

    // 收尾：最后一天的权益 + 持仓快照
    if !cur_day.is_empty() {
        equity_carry_days += count_carried(&pf, &mark_day, &cur_day);
        let eq = pf.equity(&marks);
        let mg = pf
            .margin_required(&marks)
            .map_err(|e| format!("error: 收尾保证金计算失败（持仓规格/标记价异常）: {e}"))?;
        equity.push((cur_day.clone(), pf.cash, eq, mg, eq - pf.cash));
        book.observe(
            &cur_day,
            eq,
            book_gross(&pf, &marks),
            mg,
            pf.positions.len(),
        );
        let mut snaps = snap_positions(&pf, &cur_day, &prev_time, &marks);
        positions.append(&mut snaps);
        day_last_time.push((cur_day.clone(), prev_time.clone()));
    }

    // ---------------------------------------------------------------------
    // **未建模清单 —— 期货域专属，按市场分派**（2026-10-14 缺陷单 F-3 ①）
    //
    // 🔴 为什么单列一段说明：三域的"未建模项"**语义完全不同，不许互相抄/透传**。
    //    此前期货面板只写了一句笼统话，而 A 股/ETF 的同类清单在
    //    `scripts\md_tools\src\alpha_panel.rs::UNMODELED`（`10/20/20/30% 板块规则 + 新股前 5 日
    //    不设限 + ST + 行业中性`）—— 研究者若把那份清单当成"期货的已知近似"，
    //    就会拿 A 股制度去解释期货结论（这是**错误信息进报告**，比缺信息更坏）。
    //    三域各自的**正本**：
    //      · A 股 / ETF → `alpha_panel::UNMODELED`（`md_tools alpha panel` 的 `unmodeled`）
    //      · **期货     → 本段**（`--market fut` 产物里的 `fut.unmodeled`）
    //      · 加密       → `engine_crypto` 的 `crypto.unmodeled`
    //    钉子（`apps\strategy\tests\test_fut.py`）：期货清单**不含**"新股 / 10/20/20/30% /
    //    ST 状态 / 行业中性"；A 股清单**不含**"换月 / 展期 / 整手保证金"这类期货条目。
    let mut unmodeled: Vec<String> = vec![
        // ① 涨跌停板：**写清"为什么"未建模**（不是"忘了做"）—— 需要逐日历史涨跌停价，
        //    而本仓只有**当日快照**（`ducklake_fut.fut_contract.limit_up/limit_down` 每次日更
        //    覆盖写当天一行，无历史）⇒ 历史某日到底封没封板**无法还原**。
        //    期货的涨跌停是**按品种设板**、还会随行情临时调整，**不能套 A 股的 10/20/30% 板块规则**。
        "**涨跌停板未建模**：判定「某根历史 bar 是否封板 / 能否成交」需要**逐日**的涨跌停价，\
         而本仓 `ducklake_fut.fut_contract.limit_up/limit_down` 只有**当日快照**（每次日更覆盖，\
         无历史）⇒ 历史涨跌停价不可回溯。现只有一条**廉价近似**：该 bar `vol<=0` 即拒单\
         （在 `rejects` 里逐笔可见，文案为「疑涨跌停封板/停牌」）。\
         ⚠️ 期货按**品种**设板且可能临时调整，**不得套用 A 股的板块涨跌停制度**。"
            .into(),
        "**交割月强制平仓未建模**（只在 `is_main` 落下时按 roll 平仓；交易所的限仓/强减规则未复刻）"
            .into(),
        "**交易所每日结算价的官方算法未复刻**（用当日最后一根 bar 的收盘近似；\
         结算价会影响当日保证金占用与强平判定）"
            .into(),
    ];
    // ② 换月价差（F-3 ②）：**回显生效状态**（列在不在 / 旗标开没开 / 实际记了多少）。
    //    "开"的时候也必须把**覆盖度**说清楚 —— 识别不到拼接点（库里缺该主力/次主力同日行情）
    //    的日子仍按 0 计，那是知情近似，不许当成已精确建模。
    if !store.roll_col {
        unmodeled.push(
            "**换月价差（展期价差）未建模**：bars 无 `roll_gap` 列 ⇒ 主力连续码在拼接点\
             多出来的那笔价差仍被当成策略收益。装配器 `sources.materialize_bars_fut` 已输出该列，\
             用它重跑即可（`--market fut` 缺省 `--roll-cost on`）。"
                .into(),
        );
    } else if !cfg.roll_cost {
        unmodeled.push(
            "**换月价差未建模**：`--roll-cost off` 显式关闭（`roll_gap` 列存在但**不记账**）\
             ⇒ 连续码拼接点的价差仍被当成收益（该档只用于逐位对拍/敏感性，不是缺省口径）。"
                .into(),
        );
    } else {
        unmodeled.push(format!(
            "换月价差**已建模**（口径 = 拼接点实测；记账式 `roll_gap × lots × multiplier × \
             sign(持仓)`）：本次 bars 里 **{roll_events}** 个换月事件，其中 **{roll_charged}** 次\
             落在持仓上，合计记掉 **{cost:.4}** 元（负 = 反向展期反而增收）。\
             ⚠️ **覆盖度**：识别不到拼接点的换月（库里缺该主力/次主力同日行情）按 0 计 ⇒ \
             仍属知情近似，装配层 `meta[\"roll\"][\"idt_days\"]` 是本次的覆盖天数。",
            cost = roll_cost_total
        ));
    }
    if pf.close_today_approx > 0 {
        unmodeled.push(format!(
            "**平今手续费缺档**（上期所参数文件无该字段）⇒ {} 笔平仓按平昨档近似计费，可能低估成本",
            pf.close_today_approx
        ));
    }
    if !store.specs.values().any(|s| s.fee_close_today.is_some()) {
        unmodeled.push("全部合约缺平今档 ⇒ 平今费一律近似为平昨".into());
    }
    if !store.universe_col && cfg.roll_close {
        unmodeled.push(
            "bars 无 `in_universe` 列 ⇒ **换月平仓未生效**（主力切换时旧仓位会一直持有）".into(),
        );
    }
    if store.universe_col && !store.main_col && cfg.roll_close {
        unmodeled.push(
            "bars 无 `is_main` 列 ⇒ 换月按**旧口径**判（合约掉出 `in_universe` = 主力∪次主力）。\
             ⚠️ 真库换月当天旧主力常立刻变次主力 ⇒ 该口径**可能一次都不触发**；\
             装配器（`sources.materialize_bars_fut`）现已输出 `is_main`，请用它重跑。"
                .into(),
        );
    }
    if cfg.slippage_ticks == 0.0 {
        unmodeled.push("滑点关闭（--no-slippage）".into());
    }

    let open_symbols: Vec<String> = {
        let mut v: Vec<String> = pf.positions.keys().cloned().collect();
        v.sort();
        v
    };
    Ok(FutSummary {
        trades,
        rejects,
        equity,
        positions,
        day_last_time,
        decisions_total: store.decisions_total(),
        holds_total: store.holds_total(),
        cash_final: pf.cash,
        fees_total: pf.fees_paid,
        realized_pnl: pf.realized,
        liquidations,
        equity_carry_days,
        open_positions: pf.positions.len(),
        open_symbols,
        roll_cost_total,
        roll_events,
        roll_charged,
        unmodeled,
        book,
    })
}

/// **组合名义额**（交易所口径，2026-11-02 交易口径统一 P5）：`Σ |手数 × 乘数 × 收盘价|`。
///
/// 为什么不能用「占用保证金 ÷ 保证金率」反推：保证金率是**合约级配置**，改一次配置
/// 历史名义额就跟着变，且保证金率会被四舍五入 —— 名义额必须**从手数和价格直接算**。
fn book_gross(pf: &PfFut, marks: &HashMap<String, f64>) -> f64 {
    pf.positions
        .iter()
        .map(|(sym, p)| {
            let mark = marks.get(sym).copied().unwrap_or(0.0);
            sim_core::fut::notional(mark, p.total_lots(), p.spec.multiplier).abs()
        })
        .sum()
}

/// 规格表**费率缺档**的可读报错（`bad_args` 级：这是数据/输入问题，不是内部错误）。
fn fee_gap_msg(sym: &str, col: &str, what: &str) -> String {
    format!(
        "bad_args: {sym} 的 `{col}` 为空 ⇒ **缺{what}**。期货没有手续费率就算不出净收益，\
         本仓 fail-closed（**绝不按 0 糊** —— 那会得到「能跑、指标自洽、但全错」的回测）。\
         三条出路：① 把费率补进 `ducklake_fut.fut_variety`（正本 `scripts\\v2\\期货规则.py::SPEC`，\
         口径锚点必须来自交易所/公司公开页）；② 换参数齐备的品种；\
         ③ 研究场景手工造 `--specs` 并在结论里写明是**假设值**。"
    )
}

/// 执行一条决策（目标方向协议 + `reduce_only` + 手数/比例两种数量口径）
#[allow(clippy::too_many_arguments)]
fn exec_decision(
    pf: &mut PfFut,
    trades: &mut Vec<FutTrade>,
    rejects: &mut Vec<FutReject>,
    cfg: &FutCfg,
    sym: &str,
    d: &FutDecision,
    px: f64,
    day: &str,
    bar_time: &str,
    marks: &HashMap<String, f64>,
    liquidations: &mut usize,
    spec: FutSpec,
) -> Result<(), String> {
    if d.action == "hold" {
        return Ok(()); // 显式无操作（比"当 buy"诚实）
    }
    if px <= 0.0 || !px.is_finite() {
        rejects.push(FutReject {
            decision_time: d.time.clone(),
            symbol: sym.to_string(),
            side: d.action.clone(),
            reason: format!("成交价非法（{px}）"),
        });
        return Ok(());
    }
    let dir_want = if d.action == "buy" { 1 } else { -1 };
    let cur_dir = pf.positions.get(sym).map(|p| p.dir).unwrap_or(0);
    let cur_lots = pf.positions.get(sym).map(|p| p.total_lots()).unwrap_or(0);

    // ① 反手/平仓腿：当前持反向仓 ⇒ 先平（这是"朝目标走一步"的一半）
    if cur_dir != 0 && cur_dir != dir_want {
        let lots = match d.qty {
            Some(q) if q > 0 => q.min(cur_lots),
            _ => cur_lots,
        };
        let before = pf.trades.len();
        let (fee, pnl, approx) = pf.close(sym, lots, px, day, cfg.close_pref)?;
        let after = pf.trades[before..].to_vec();
        for t in after.iter() {
            trades.push(FutTrade {
                decision_time: d.time.clone(),
                symbol: sym.to_string(),
                time: bar_time.to_string(),
                trading_day: day.to_string(),
                action: if t.lots == cur_lots {
                    "close".into()
                } else {
                    "reduce".into()
                },
                side: if t.dir > 0 {
                    "long".into()
                } else {
                    "short".into()
                },
                lots: t.lots,
                price: t.price,
                fee: t.fee,
                fee_approx: t.fee_approx,
                close_today: t.close_today,
                pnl: t.pnl,
                note: format!("腿1 平仓（反向信号）；fee={fee:.4} pnl={pnl:.2} approx={approx}"),
            });
        }
        // 平仓腿完成后**到此为止** —— 与加密域同口径：反向信号 = 平仓，
        // **不自动反手**（反手要两条决策；manage 的 `ctx.target` 会展开成两条并带 `step`，
        // 且 `step` 正是 `merge` 去重键的一部分 —— 加密域曾因 `step` 缺位把反手折叠成平仓）
        return Ok(());
    }

    // ② `reduce_only` 的语义边界：它**只能平反向仓**（空仓/同向一律拒单）。
    // 走到这里说明要么空仓、要么同向持仓 —— 两种都不该由 reduce_only 开仓。
    if d.reduce_only {
        rejects.push(FutReject {
            decision_time: d.time.clone(),
            symbol: sym.to_string(),
            side: d.action.clone(),
            reason: format!(
                "reduce_only 决策只允许平反向仓（当前{}）⇒ 拒单",
                if cur_dir == 0 {
                    "空仓"
                } else {
                    "同向持仓"
                }
            ),
        });
        return Ok(());
    }

    // ③ 开仓/加仓腿
    let eq = pf.equity(marks);
    // A5：同上 —— 保证金算不出来时**不许**当 0 放行开仓
    let required_now = pf
        .margin_required(marks)
        .map_err(|e| format!("error: 开仓前保证金计算失败: {e}"))?;
    let available = (eq - required_now).max(0.0);
    let one = fut::margin_required(px, 1, &spec) + fut::open_fee(px, 1, &spec);
    if one <= 0.0 {
        rejects.push(FutReject {
            decision_time: d.time.clone(),
            symbol: sym.to_string(),
            side: d.action.clone(),
            reason: "单保证金为 0（规格异常）".into(),
        });
        return Ok(());
    }
    let lots_want: i64 = match (d.qty, d.frac) {
        (Some(q), _) => q,
        (None, Some(f)) => fut::round_lots(f * available / one),
        (None, None) => fut::round_lots(cfg.size_fraction * available / one),
    };
    // 已有同向仓时，`available` 已扣掉本仓占用 ⇒ 加仓所需按增量算
    let held = pf.positions.get(sym).map(|p| p.total_lots()).unwrap_or(0);
    if held > 0 && d.qty.is_none() && d.frac.is_none() {
        rejects.push(FutReject {
            decision_time: d.time.clone(),
            symbol: sym.to_string(),
            side: d.action.clone(),
            reason: "已持同向仓且未给 qty/frac ⇒ 拒绝重复加仓（避免每根 bar 满仓叠加）".into(),
        });
        return Ok(());
    }
    if lots_want <= 0 {
        rejects.push(FutReject {
            decision_time: d.time.clone(),
            symbol: sym.to_string(),
            side: d.action.clone(),
            reason: format!("可用资金 {available:.2} 不足一手（单手需 {one:.2}）"),
        });
        return Ok(());
    }
    // max_positions：新标的才计数
    if cfg.max_positions > 0 && held == 0 && pf.positions.len() >= cfg.max_positions {
        rejects.push(FutReject {
            decision_time: d.time.clone(),
            symbol: sym.to_string(),
            side: d.action.clone(),
            reason: format!("超过 max_positions={}", cfg.max_positions),
        });
        return Ok(());
    }
    // 资金约束：按可用资金缩手数，缩到 0 就拒单（不静默超卖）
    let affordable = fut::round_lots(available / one);
    let lots = lots_want.min(affordable);
    if lots <= 0 {
        rejects.push(FutReject {
            decision_time: d.time.clone(),
            symbol: sym.to_string(),
            side: d.action.clone(),
            reason: format!("可用资金 {available:.2} 开不起 {lots_want} 手"),
        });
        return Ok(());
    }
    // 滑点：买加价、卖减价（按 tick 整数倍）
    let px_fill = fut::apply_slippage_ticks(px, dir_want, cfg.slippage_ticks, spec.price_tick);
    let before = pf.trades.len();
    pf.open(sym, dir_want, lots, px_fill, spec, day)?;
    let t = &pf.trades[before];
    trades.push(FutTrade {
        decision_time: d.time.clone(),
        symbol: sym.to_string(),
        time: bar_time.to_string(),
        trading_day: day.to_string(),
        action: if held == 0 {
            "open".into()
        } else {
            "add".into()
        },
        side: if dir_want > 0 {
            "long".into()
        } else {
            "short".into()
        },
        lots: t.lots,
        price: t.price,
        fee: t.fee,
        fee_approx: false,
        close_today: false,
        pnl: 0.0,
        note: format!("滑点 {} tick ⇒ 成交价 {px_fill}", cfg.slippage_ticks),
    });
    let _ = liquidations;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use duckdb::Connection as C2;

    fn tmpdir(tag: &str) -> std::path::PathBuf {
        let d = std::env::temp_dir().join(format!(
            "adata_fut_{tag}_{}",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&d).unwrap();
        d
    }

    /// 造 bars.parquet / decisions.parquet / specs.parquet（列契约与装配侧一致）
    fn fixture(
        dir: &std::path::Path,
        bars: &[&str],
        dec: &[&str],
        specs: &[&str],
    ) -> (String, String, String) {
        fixture_cols(
            dir,
            "ts_code, time, trading_day, open, high, low, close, vol, in_universe",
            bars,
            dec,
            specs,
        )
    }

    /// 同上，但 bars 的列清单可自定义（用于**可选列**场景，如 2026-10-13 新增的 `is_main`）
    fn fixture_cols(
        dir: &std::path::Path,
        bars_cols: &str,
        bars: &[&str],
        dec: &[&str],
        specs: &[&str],
    ) -> (String, String, String) {
        let con = C2::open_in_memory().unwrap();
        let b = dir.join("bars.parquet");
        let d = dir.join("decisions.parquet");
        let s = dir.join("specs.parquet");
        for (path, cols, body) in [
            (&b, bars_cols, bars),
            (
                &d,
                "ts_code, time, action, qty, frac, reduce_only, step",
                dec,
            ),
            (
                &s,
                "symbol, multiplier, price_tick, margin_rate, fee_open, fee_close, \
                 fee_close_today, fee_mode",
                specs,
            ),
        ] {
            let p = q(&path.to_string_lossy());
            // ⚠️ 两处 VALUES 语法硬要求（都踩过）：
            //   ① 每一行**必须自己带括号**（`VALUES (…),(…)`）—— 漏了报
            //      `Parser Error: syntax error at or near "'T1.X'"`（看着像引号问题，实为缺括号）；
            //   ② 别名列表**只能是列名、不能带类型**（`AS v(a,b)` ✓ / `AS v(a VARCHAR,…)` ✗
            //      报 `syntax error at or near "VARCHAR"`）。
            let rows: Vec<String> = body.iter().map(|r| format!("({r})")).collect();
            let sql = format!(
                "COPY (SELECT * FROM (VALUES {}) AS v({cols})) TO '{p}' (FORMAT PARQUET)",
                rows.join(",")
            );
            con.execute(&sql, []).unwrap();
        }
        (
            b.to_string_lossy().into_owned(),
            d.to_string_lossy().into_owned(),
            s.to_string_lossy().into_owned(),
        )
    }

    fn spec_row() -> Vec<&'static str> {
        // 类螺纹：乘数 10、tick 1、保证金 10%、开/平昨 1 元/手（按手）、平今缺档
        vec!["'T1.X',10.0,1.0,0.10,1.0,1.0,NULL,'by_lot'"]
    }

    /// **DEF-20261026-20 判据（期货侧，端到端能变红）**：decisions 带契约外列 ⇒
    /// `FutStore::open` 必须 `bad_args` 点名；诊断列 `c000_hold_days` ⇒ 放行（存量 sweep 产物
    /// 就带这种列 —— 实测 4210 份 decisions 里 9 份）。
    ///
    /// **能变红**：删掉 `FutStore::open` 里那句 `check_decision_contract_columns` ⇒ 红。
    #[test]
    fn unknown_decision_column_is_rejected_and_named() {
        // ① 契约外列 ⇒ 拒跑并点名
        let dir = tmpdir("fut_stoploss");
        let dec = ["'T1.X','2026-10-13 09:00:00','buy',1,NULL,false,0,0.15"];
        let (b, d, s) = fixture_with_dec_cols(
            &dir,
            "ts_code, time, action, qty, frac, reduce_only, step, stop_loss",
            &dec,
        );
        let e = FutStore::open(&b, &d, &s).expect_err("契约外列必须拒跑");
        assert!(e.starts_with("bad_args:"), "{e}");
        assert!(e.contains("stop_loss"), "文案必须点名该列：{e}");
        std::fs::remove_dir_all(&dir).ok();

        // ② 诊断列 `c000_hold_days`（sweep 变体列）⇒ 放行，且不影响成交
        let dir = tmpdir("fut_diagcol");
        let (b, d, s) = fixture_with_dec_cols(
            &dir,
            "ts_code, time, action, qty, frac, reduce_only, step, c000_hold_days",
            &["'T1.X','2026-10-13 09:00:00','buy',1,NULL,false,0,5"],
        );
        let store = FutStore::open(&b, &d, &s).expect("诊断列必须放行（存量 sweep 产物就带它）");
        let mut cfg = FutCfg::default();
        cfg.capital = 10_000.0;
        cfg.slippage_ticks = 0.0;
        let sum = run(&store, &cfg).expect("run");
        assert_eq!(sum.trades.len(), 1, "{:?}", sum.trades);
        std::fs::remove_dir_all(&dir).ok();
    }

    /// **2026-11-02 交易口径统一 P5 判据（期货）**：产物必须有「敞口倍数 / 保证金占用」，
    /// 且两个数是**从手数与价格直接算**的（不是拿保证金 ÷ 保证金率反推）。
    ///
    /// 构造：1 手、乘数 10、价 3000 ⇒ 名义 **30,000**；保证金率 10% ⇒ 占用 **3,000**；
    /// 本金 100,000 ⇒ 敞口 ≈ **0.30**、保证金占用 ≈ **0.03**（相差 10× = 1/保证金率）。
    /// **能变红**：把 `book_gross` 换成 `mg * 10.0`（用保证金反推名义）⇒ 只要保证金率被改，
    /// 名义就跟着变；把 `observe` 删掉 ⇒ `n_obs=0`。
    #[test]
    fn book_reports_gross_and_margin_for_futures() {
        let dir = tmpdir("fut_book");
        let bars = [
            "'T1.X','2026-10-13 09:00:00','20261013',3000.0,3010.0,2990.0,3000.0,10.0,true",
            "'T1.X','2026-10-14 09:00:00','20261014',3000.0,3010.0,2990.0,3000.0,10.0,true",
        ];
        let dec = ["'T1.X','2026-10-13 09:00:00','buy',1,NULL,false,0"];
        let (b, d, s) = fixture(&dir, &bars, &dec, &spec_row());
        let store = FutStore::open(&b, &d, &s).expect("open");
        let mut cfg = FutCfg::default();
        cfg.capital = 100_000.0;
        cfg.slippage_ticks = 0.0;
        let sum = run(&store, &cfg).expect("run");
        assert_eq!(sum.trades.len(), 1, "应有 1 笔成交：{:?}", sum.rejects);
        assert!(sum.book.n_obs() >= 1, "交易日级采样至少 1 次");
        let g = sum.book.gross_peak();
        let m = sum.book.margin_peak();
        assert!(
            (0.28..0.33).contains(&g),
            "名义 30,000 ÷ 权益 ≈100,000 ⇒ 敞口 ≈0.30，实际 {g}"
        );
        assert!(
            (0.025..0.035).contains(&m),
            "保证金 3,000 ÷ 权益 ≈100,000 ⇒ 占用 ≈0.03，实际 {m}"
        );
        assert!(g > m * 9.0, "10% 保证金率 ⇒ 敞口/占用 ≈10×（实际 {g}/{m}）");
        std::fs::remove_dir_all(&dir).ok();
    }

    /// 造一份 **decisions 列清单可自定义** 的 fixture（DEF-20261026-08 负例用）
    fn fixture_with_dec_cols(
        dir: &std::path::Path,
        dec_cols: &str,
        dec: &[&str],
    ) -> (String, String, String) {
        let con = C2::open_in_memory().unwrap();
        let b = dir.join("bars.parquet");
        let d = dir.join("decisions.parquet");
        let s = dir.join("specs.parquet");
        for (path, cols, body) in [
            (
                &b,
                "ts_code, time, trading_day, open, high, low, close, vol, in_universe",
                &vec![
                    "'T1.X','2026-10-13 09:00:00','20261013',3000.0,3010.0,2990.0,3000.0,10.0,true",
                    "'T1.X','2026-10-13 09:01:00','20261013',3000.0,3010.0,2990.0,3005.0,10.0,true",
                ][..],
            ),
            (&d, dec_cols, dec),
            (
                &s,
                "symbol, multiplier, price_tick, margin_rate, fee_open, fee_close, \
                 fee_close_today, fee_mode",
                &spec_row()[..],
            ),
        ] {
            let p = q(&path.to_string_lossy());
            let rows: Vec<String> = body.iter().map(|r| format!("({r})")).collect();
            let sql = format!(
                "COPY (SELECT * FROM (VALUES {}) AS v({cols})) TO '{p}' (FORMAT PARQUET)",
                rows.join(",")
            );
            con.execute(&sql, []).unwrap();
        }
        (
            b.to_string_lossy().into_owned(),
            d.to_string_lossy().into_owned(),
            s.to_string_lossy().into_owned(),
        )
    }

    /// **DEF-20261026-08 判据（负例，能变红）**：期货 decisions 带 `weight` / `leverage` /
    /// `close_frac` 列 ⇒ `bad_args`（文案点名**期货 + 列名 + 替代写法**）。
    ///
    /// 修前实测：`engine_fut.rs` 全文 "weight" 出现 **0 次**（`FutDecision` 只有 5 字段），
    /// 决策列被静默丢弃 ⇒ 仓位按 `qty`/`frac`/`size_fraction` 另算，而报告一切正常。
    ///
    /// **能变红**：把 `input::DECISION_FIELD_SPECS` 里 `weight` 的 `fut` 改成 `true`
    /// （= 假装期货消费 weight）⇒ 本用例立刻红。
    #[test]
    fn unsupported_decision_columns_are_rejected_not_silently_dropped() {
        for (col, alt) in [
            ("weight", "qty"),
            ("leverage", "margin_rate"),
            ("close_frac", "frac"),
        ] {
            let dir = tmpdir(&format!("fut_dec_{col}"));
            let cols = format!("ts_code, time, action, qty, frac, reduce_only, step, {col}");
            // 第 8 列（该能力列）给个真值 —— 证明"给了也不许当没看见"
            let dec = ["'T1.X','2026-10-13 09:00:00','buy',1,NULL,false,0,0.5"];
            let (b, d, s) = fixture_with_dec_cols(&dir, &cols, &dec);
            let e = FutStore::open(&b, &d, &s)
                .expect_err(&format!("期货不消费 {col} ⇒ 必须 bad_args，不许静默丢弃"));
            assert!(e.starts_with("bad_args:"), "{col}: {e}");
            assert!(e.contains(col), "{col}: 文案须点名列名: {e}");
            assert!(e.contains("期货"), "{col}: 文案须点名域: {e}");
            assert!(e.contains(alt), "{col}: 文案须给替代写法（含 {alt}）: {e}");
            std::fs::remove_dir_all(&dir).ok();
        }
        // 对照组：**不带**这三列 ⇒ 正常打开（防"一刀切拒掉所有决策文件"）
        let dir = tmpdir("fut_dec_ok");
        let dec = ["'T1.X','2026-10-13 09:00:00','buy',1,NULL,false,0"];
        let (b, d, s) = fixture_with_dec_cols(
            &dir,
            "ts_code, time, action, qty, frac, reduce_only, step",
            &dec,
        );
        FutStore::open(&b, &d, &s).expect("不带未支持列时必须放行");
        std::fs::remove_dir_all(&dir).ok();
    }

    /// **单日手算对拍**：开仓 → 次日平仓，逐项与手算值核对。
    ///
    /// 手算（保证金 10%、乘数 10、手续费 1 元/手、滑点 0）：
    /// · 第 1 日 09:00 决策 buy 1 手 → 次根开盘 3000 成交 ⇒ 保证金 3000、手续费 1、现金 9999
    /// · 第 2 日 09:00 决策 sell（持多 ⇒ 平仓）→ 次根开盘 3100 成交
    ///   ⇒ 盈亏 (3100-3000)×10×1 = **1000**、平昨费 1、现金 = 9999 + 1000 - 1 = **10998**
    /// · 权益（第 2 日收盘 3100、无仓）= 10998
    /// **A4（2026-10-21 审查）**：晚于末根 bar 的决策必须进 `rejects`，不许静默丢单。
    ///
    /// 修前：主循环只消费"有对应 bar 且 exec_here"的决策，循环结束**不再扫残留** ⇒
    /// 区间末端那几笔既不成交也不留痕（"交易数比策略想发的少几笔"，排查会一路怀疑到策略逻辑）。
    /// 另外钉住"该合约本窗没有任何 bar"那一路的文案（数据/区间问题，处置完全不同）。
    #[test]
    fn residual_decisions_are_rejected_not_dropped() {
        let dir = tmpdir("fut_residual");
        let bars = [
            "'T1.X','2026-10-13 09:00:00','20261013',3000.0,3010.0,2990.0,3000.0,10.0,true",
            "'T1.X','2026-10-13 09:01:00','20261013',3000.0,3010.0,2990.0,3005.0,10.0,true",
        ];
        let dec = [
            // ① 晚于末根 bar（区间末端）：NextOpen 模式下没有下一根可成交
            "'T1.X','2026-10-13 09:01:00','buy',1,NULL,false,0",
            // ② 该合约本窗没有任何 bar
            "'T2.X','2026-10-13 09:00:00','buy',1,NULL,false,0",
        ];
        // T2.X **有规格但本窗没有任何 bar**（数据/区间问题那一路）
        let mut specs = spec_row();
        specs.push("'T2.X',10.0,1.0,0.10,1.0,1.0,NULL,'by_lot'");
        let (b, d, s) = fixture(&dir, &bars, &dec, &specs);
        let store = FutStore::open(&b, &d, &s).expect("open");
        let mut cfg = FutCfg::default();
        cfg.capital = 10_000.0;
        cfg.slippage_ticks = 0.0;
        let sum = run(&store, &cfg).expect("run");

        assert_eq!(sum.trades.len(), 0, "本窗不该有成交：{:?}", sum.trades);
        let reasons: Vec<String> = sum.rejects.iter().map(|r| r.reason.clone()).collect();
        assert!(
            reasons.iter().any(|r| r.contains("晚于该合约本窗末根 bar")),
            "① 区间末端残留决策必须记 rejects：{reasons:?}"
        );
        assert!(
            reasons.iter().any(|r| r.contains("本窗没有任何 bar")),
            "② 无 bar 合约的决策必须记 rejects（文案要分得开）：{reasons:?}"
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn single_day_hand_computed_matches_engine() {
        let dir = tmpdir("hand");
        let bars = [
            // 第 1 日：两根（决策落在第一根，次根开盘成交）
            "'T1.X','2026-10-13 09:00:00','20261013',3000.0,3010.0,2990.0,3000.0,10.0,true",
            "'T1.X','2026-10-13 09:01:00','20261013',3000.0,3010.0,2990.0,3005.0,10.0,true",
            // 第 2 日：决策落在第一根，次根开盘成交
            "'T1.X','2026-10-14 09:00:00','20261014',3050.0,3110.0,3040.0,3080.0,10.0,true",
            "'T1.X','2026-10-14 09:01:00','20261014',3100.0,3120.0,3090.0,3100.0,10.0,true",
        ];
        let dec = [
            "'T1.X','2026-10-13 09:00:00','buy',1,NULL,false,0",
            "'T1.X','2026-10-14 09:00:00','sell',1,NULL,false,0",
        ];
        let (b, d, s) = fixture(&dir, &bars, &dec, &spec_row());
        let store = FutStore::open(&b, &d, &s).expect("open");
        let mut cfg = FutCfg::default();
        cfg.capital = 10_000.0;
        cfg.slippage_ticks = 0.0;
        let sum = run(&store, &cfg).expect("run");

        assert_eq!(sum.trades.len(), 2, "应恰好开/平各一笔：{:?}", sum.trades);
        let open = &sum.trades[0];
        assert_eq!(
            (open.action.as_str(), open.lots, open.fee),
            ("open", 1, 1.0)
        );
        assert!((open.price - 3000.0).abs() < 1e-9, "开仓价 {}", open.price);
        let close = &sum.trades[1];
        assert_eq!(close.action.as_str(), "close");
        assert!((close.pnl - 1000.0).abs() < 1e-9, "平仓盈亏 {}", close.pnl);
        assert!(
            (sum.cash_final - 10_998.0).abs() < 1e-9,
            "期末现金 {}",
            sum.cash_final
        );
        assert!((sum.fees_total - 2.0).abs() < 1e-9);
        // 权益：第 1 日收盘（3005）× 1 手 ⇒ 9999 + 50 = 10049；第 2 日 10998
        assert_eq!(sum.equity.len(), 2, "{:?}", sum.equity);
        assert_eq!(sum.equity[0].0, "20261013");
        assert!(
            (sum.equity[0].2 - 10_049.0).abs() < 1e-9,
            "{:?}",
            sum.equity[0]
        );
        assert_eq!(sum.equity[1].0, "20261014");
        assert!(
            (sum.equity[1].2 - 10_998.0).abs() < 1e-9,
            "{:?}",
            sum.equity[1]
        );
        assert_eq!(sum.open_positions, 0);
        std::fs::remove_dir_all(&dir).ok();
    }

    /// **日级持仓快照**：手数/今仓/保证金/浮盈逐项手算核对，**并与同日的权益行交叉验证**
    /// （浮盈之和必须等于 `equity − cash` —— 两条独立算出来的数对不上就是 bug）。
    #[test]
    fn positions_snapshot_is_day_level_and_matches_equity() {
        let dir = tmpdir("pos_snap");
        let bars = [
            "'T1.X','2026-10-13 09:00:00','20261013',3000.0,3010.0,2990.0,3000.0,10.0,true",
            "'T1.X','2026-10-13 09:01:00','20261013',3000.0,3010.0,2990.0,3005.0,10.0,true",
            // 第 2 日**无决策**（继续持有）⇒ 仍要落一行快照
            "'T1.X','2026-10-14 09:00:00','20261014',3050.0,3110.0,3040.0,3080.0,10.0,true",
            "'T1.X','2026-10-14 09:01:00','20261014',3080.0,3120.0,3070.0,3100.0,10.0,true",
        ];
        let dec = ["'T1.X','2026-10-13 09:00:00','buy',1,NULL,false,0"];
        let (b, d, s) = fixture(&dir, &bars, &dec, &spec_row());
        let store = FutStore::open(&b, &d, &s).unwrap();
        let mut cfg = FutCfg::default();
        cfg.slippage_ticks = 0.0;
        let sum = run(&store, &cfg).unwrap();

        assert_eq!(
            sum.positions.len(),
            2,
            "两个交易日各一行：{:?}",
            sum.positions
        );
        let p1 = &sum.positions[0];
        assert_eq!(
            (
                p1.trading_day.as_str(),
                p1.symbol.as_str(),
                p1.side.as_str(),
                p1.lots
            ),
            ("20261013", "T1.X", "long", 1)
        );
        // 🔴 `time` = 该交易日**末根 bar 的时刻**（= manage 决策的可执行时刻）
        assert_eq!(p1.time, "2026-10-13 09:01:00", "快照时刻 {}", p1.time);
        assert_eq!(sum.positions[1].time, "2026-10-14 09:01:00");
        assert_eq!(p1.lots_today, 1, "第 1 日开仓 ⇒ 今仓 1 手");
        assert!(
            (p1.entry_price - 3000.0).abs() < 1e-9,
            "开仓价 {}",
            p1.entry_price
        );
        assert!(
            (p1.mark_price - 3005.0).abs() < 1e-9,
            "标记价 {}",
            p1.mark_price
        );
        // 保证金 = 3005 × 10 × 10% = 3005；浮盈 = (3005-3000)×10×1 = 50
        assert!((p1.margin - 3005.0).abs() < 1e-9, "保证金 {}", p1.margin);
        assert!(
            (p1.unrealized - 50.0).abs() < 1e-9,
            "浮盈 {}",
            p1.unrealized
        );

        let p2 = &sum.positions[1];
        assert_eq!(p2.trading_day.as_str(), "20261014");
        assert_eq!(p2.lots_today, 0, "第 2 日没开仓 ⇒ 今仓 0（全是昨仓）");
        assert!((p2.mark_price - 3100.0).abs() < 1e-9);
        assert!((p2.margin - 3100.0).abs() < 1e-9);
        assert!((p2.unrealized - 1000.0).abs() < 1e-9);

        // 交叉验证：同一天的「浮盈之和」必须等于「权益 − 现金」
        for day in ["20261013", "20261014"] {
            let un_snap: f64 = sum
                .positions
                .iter()
                .filter(|p| p.trading_day == day)
                .map(|p| p.unrealized)
                .sum();
            let e = sum.equity.iter().find(|e| e.0 == day).unwrap();
            assert!(
                (un_snap - (e.2 - e.1)).abs() < 1e-9,
                "{day}: 快照浮盈 {un_snap} ≠ 权益-现金 {}",
                e.2 - e.1
            );
        }
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn equity_uses_same_day_close_not_next_day_open() {
        // 第 1 日收盘 3000（决策已成交），第 2 日首根开盘 3900 且无成交 ⇒
        // 第 1 日权益必须是 3000 计价的 9999，不是 3900 计价的 8999
        let dir = tmpdir("eq_day");
        let bars = [
            "'T1.X','2026-10-13 09:00:00','20261013',3000.0,3000.0,3000.0,3000.0,1.0,true",
            "'T1.X','2026-10-13 09:01:00','20261013',3000.0,3000.0,3000.0,3000.0,1.0,true",
            "'T1.X','2026-10-14 09:00:00','20261014',3900.0,3900.0,3900.0,3900.0,1.0,true",
        ];
        let dec = ["'T1.X','2026-10-13 09:00:00','buy',1,NULL,false,0"];
        let (b, d, s) = fixture(&dir, &bars, &dec, &spec_row());
        let store = FutStore::open(&b, &d, &s).unwrap();
        let mut cfg = FutCfg::default();
        cfg.slippage_ticks = 0.0;
        let sum = run(&store, &cfg).unwrap();
        let d1 = sum
            .equity
            .iter()
            .find(|e| e.0 == "20261013")
            .expect("第1日");
        assert!(
            (d1.2 - 9_999.0).abs() < 1e-9,
            "第 1 日权益须按当日收盘 3000 计（9999），得 {} —— 若得 18999 说明取了下一天的开盘价",
            d1.2
        );
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn unknown_action_is_rejected_not_treated_as_buy() {
        let dir = tmpdir("bad_action");
        let bars = [
            "'T1.X','2026-10-13 09:00:00','20261013',3000.0,3000.0,3000.0,3000.0,1.0,true",
            "'T1.X','2026-10-13 09:01:00','20261013',3000.0,3000.0,3000.0,3000.0,1.0,true",
        ];
        let dec = ["'T1.X','2026-10-13 09:00:00','enter',1,NULL,false,0"];
        let (b, d, s) = fixture(&dir, &bars, &dec, &spec_row());
        let e = FutStore::open(&b, &d, &s).expect_err("未知 action 必须拒跑");
        assert!(e.contains("未知 action"), "{e}");
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn missing_trading_day_is_rejected() {
        // 缺 trading_day 列 ⇒ 拒跑（夜盘归属是硬要求，不许按自然日推）
        let dir = tmpdir("no_day");
        let con = C2::open_in_memory().unwrap();
        let b = dir.join("bars.parquet");
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES ('T1.X','2026-10-13 09:00:00',3000.0,3000.0,3000.0,3000.0,1.0)) \
                 v(ts_code, time, open, high, low, close, vol)) TO '{}' (FORMAT PARQUET)",
                q(&b.to_string_lossy())
            ),
            [],
        )
        .unwrap();
        let dec = dir.join("decisions.parquet");
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES ('T1.X','2026-10-13 09:00:00','buy')) \
                 v(ts_code, time, action)) TO '{}' (FORMAT PARQUET)",
                q(&dec.to_string_lossy())
            ),
            [],
        )
        .unwrap();
        let sp = dir.join("specs.parquet");
        con.execute(
            &format!(
                "COPY (SELECT * FROM (VALUES ({})) AS v(symbol, multiplier, price_tick, margin_rate, \
                 fee_open, fee_close, fee_close_today, fee_mode)) TO '{}' (FORMAT PARQUET)",
                spec_row()[0],
                q(&sp.to_string_lossy())
            ),
            [],
        )
        .unwrap();
        let e = FutStore::open(
            &b.to_string_lossy(),
            &dec.to_string_lossy(),
            &sp.to_string_lossy(),
        )
        .expect_err("缺 trading_day 必须拒跑");
        assert!(e.contains("trading_day"), "{e}");
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn roll_closes_position_when_symbol_leaves_universe() {
        // 第 2 日主力切走（in_universe=false）⇒ 以该 bar 开盘平仓，记 action=roll
        let dir = tmpdir("roll");
        let bars = [
            "'T1.X','2026-10-13 09:00:00','20261013',3000.0,3000.0,3000.0,3000.0,1.0,true",
            "'T1.X','2026-10-13 09:01:00','20261013',3000.0,3000.0,3000.0,3000.0,1.0,true",
            "'T1.X','2026-10-14 09:00:00','20261014',3050.0,3050.0,3050.0,3050.0,1.0,false",
        ];
        let dec = ["'T1.X','2026-10-13 09:00:00','buy',1,NULL,false,0"];
        let (b, d, s) = fixture(&dir, &bars, &dec, &spec_row());
        let store = FutStore::open(&b, &d, &s).unwrap();
        let mut cfg = FutCfg::default();
        cfg.slippage_ticks = 0.0;
        let sum = run(&store, &cfg).unwrap();
        let roll = sum
            .trades
            .iter()
            .find(|t| t.action == "roll")
            .expect("应有换月平仓");
        assert!((roll.price - 3050.0).abs() < 1e-9);
        assert!((roll.pnl - 500.0).abs() < 1e-9, "{}", roll.pnl);
        assert_eq!(sum.open_positions, 0);
        std::fs::remove_dir_all(&dir).ok();
    }

    /// 🔴 **真数据实测出来的那条**（2026-10-13 第 5 轮）：换月当天旧主力**立刻变次主力**
    /// ⇒ `in_universe`（主力∪次主力）仍为 True。所以换月必须看 **`is_main`**：
    /// 本用例里 `in_universe` 全程 True 而 `is_main` 第 2 日落下 ⇒ 仍要换月平仓。
    #[test]
    fn roll_uses_is_main_not_in_universe() {
        let dir = tmpdir("roll_main");
        let bars = [
            // ts_code,time,trading_day,o,h,l,c,vol,in_universe,is_main
            "'T1.X','2026-10-13 09:00:00','20261013',3000.0,3000.0,3000.0,3000.0,1.0,true,true",
            "'T1.X','2026-10-13 09:01:00','20261013',3000.0,3000.0,3000.0,3000.0,1.0,true,true",
            // 换月日：**仍在 universe（次主力），但不是主力了**
            "'T1.X','2026-10-14 09:00:00','20261014',3050.0,3050.0,3050.0,3050.0,1.0,true,false",
        ];
        let dec = ["'T1.X','2026-10-13 09:00:00','buy',1,NULL,false,0"];
        let (b, d, s) = fixture_cols(
            &dir,
            "ts_code, time, trading_day, open, high, low, close, vol, in_universe, is_main",
            &bars,
            &dec,
            &spec_row(),
        );
        let store = FutStore::open(&b, &d, &s).unwrap();
        assert!(store.universe_col && store.main_col);
        let mut cfg = FutCfg::default();
        cfg.slippage_ticks = 0.0;
        let sum = run(&store, &cfg).unwrap();
        let roll = sum
            .trades
            .iter()
            .find(|t| t.action == "roll")
            .expect("`is_main` 落下就必须换月（哪怕 in_universe 还是 True）");
        assert!((roll.price - 3050.0).abs() < 1e-9);
        assert!(roll.note.contains("主力"), "{}", roll.note);
        assert_eq!(sum.open_positions, 0);
        std::fs::remove_dir_all(&dir).ok();
    }

    /// 反向：**没有** `is_main` 列时，旧口径（`in_universe`）必须仍然生效且行为一致
    /// —— 这是"加列不改旧行为"的可证伪判据。
    #[test]
    fn roll_without_is_main_column_keeps_legacy_semantics() {
        let dir = tmpdir("roll_legacy");
        let bars = [
            // 仍在 universe（True）但**没有 is_main 列** ⇒ 不该换月（旧口径本来就不触发）
            "'T1.X','2026-10-13 09:00:00','20261013',3000.0,3000.0,3000.0,3000.0,1.0,true",
            "'T1.X','2026-10-13 09:01:00','20261013',3000.0,3000.0,3000.0,3000.0,1.0,true",
            "'T1.X','2026-10-14 09:00:00','20261014',3050.0,3050.0,3050.0,3050.0,1.0,true",
        ];
        let dec = ["'T1.X','2026-10-13 09:00:00','buy',1,NULL,false,0"];
        let (b, d, s) = fixture(&dir, &bars, &dec, &spec_row());
        let store = FutStore::open(&b, &d, &s).unwrap();
        assert!(store.universe_col && !store.main_col);
        let mut cfg = FutCfg::default();
        cfg.slippage_ticks = 0.0;
        let sum = run(&store, &cfg).unwrap();
        assert!(
            !sum.trades.iter().any(|t| t.action == "roll"),
            "旧口径下不应换月"
        );
        assert_eq!(sum.open_positions, 1, "旧口径：仓位一直持有");
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn missing_spec_for_decision_symbol_is_fail_closed() {
        let dir = tmpdir("no_spec");
        let bars = [
            "'T1.X','2026-10-13 09:00:00','20261013',3000.0,3000.0,3000.0,3000.0,1.0,true",
            "'T1.X','2026-10-13 09:01:00','20261013',3000.0,3000.0,3000.0,3000.0,1.0,true",
        ];
        let dec = ["'T1.X','2026-10-13 09:00:00','buy',1,NULL,false,0"];
        let specs = ["'OTHER.Y',10.0,1.0,0.10,1.0,1.0,NULL,'by_lot'"];
        let (b, d, s) = fixture(&dir, &bars, &dec, &specs);
        let e = FutStore::open(&b, &d, &s).expect_err("缺规格必须拒跑");
        assert!(e.contains("没有规格"), "{e}");
        std::fs::remove_dir_all(&dir).ok();
    }

    /// 🔴 **费率缺档必须报成可读的 `bad_args`**（2026-10-13 接续轮）：
    /// 原先读 NULL 的 `fee_open` 会抛 **duckdb 底层错误**
    /// （`Invalid column type Null at index: 4, name: CAST(fee_open AS "DOUBLE")`）+ rc=3，
    /// 读的人看不出"缺费率、去补 fut_variety" —— 报错方向错比没报错更坏。
    /// 实测触发源：真库 `RB`（`by_amount` + 三档费率全 NULL，全库唯一）。
    #[test]
    fn null_fee_rate_is_readable_bad_args_not_duckdb_error() {
        let dir = tmpdir("null_fee");
        let bars = [
            "'T1.X','2026-10-13 09:00:00','20261013',3000.0,3010.0,2990.0,3000.0,10.0,true",
            "'T1.X','2026-10-13 09:01:00','20261013',3000.0,3010.0,2990.0,3005.0,10.0,true",
        ];
        let dec = ["'T1.X','2026-10-13 09:00:00','buy',1,NULL,false,0"];
        for tag in ["by_amount", "by_lot"] {
            // fee_open/fee_close = NULL；fee_close_today 也 NULL（合法：平今缺档）
            let specs = [&format!("'T1.X',10.0,1.0,0.10,NULL,NULL,NULL,'{tag}'")[..]];
            let (b, d, s) = fixture(&dir, &bars, &dec, &specs);
            let e = FutStore::open(&b, &d, &s).expect_err("缺费率必须拒跑");
            assert!(
                e.contains("缺手续费率"),
                "{tag}: 文案要指名缺什么；实得 {e}"
            );
            assert!(e.contains("fut_variety"), "{tag}: 要指出补哪儿；实得 {e}");
            assert!(
                !e.contains("Invalid column type"),
                "{tag}: 不该漏底层 duckdb 错误"
            );
        }
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn short_side_and_margin_gate() {
        // 1 万本金、保证金 10%、价 3000×10 = 名义 30000 ⇒ 单手保证金 3000
        // frac=1.0 时最多 3 手（3×3001 = 9003 ≤ 10000）⇒ 第 4 手被资金约束挡掉
        let dir = tmpdir("gate");
        let bars = [
            "'T1.X','2026-10-13 09:00:00','20261013',3000.0,3000.0,3000.0,3000.0,1.0,true",
            "'T1.X','2026-10-13 09:01:00','20261013',3000.0,3000.0,3000.0,3000.0,1.0,true",
        ];
        let dec = [
            "'T1.X','2026-10-13 09:00:00','sell',5,NULL,false,0",
            "'T1.X','2026-10-13 09:00:00','sell',1,NULL,false,1",
        ];
        let (b, d, s) = fixture(&dir, &bars, &dec, &spec_row());
        let store = FutStore::open(&b, &d, &s).unwrap();
        let mut cfg = FutCfg::default();
        cfg.slippage_ticks = 0.0;
        let sum = run(&store, &cfg).unwrap();
        // 第一条 sell 5 手 ⇒ 缩到 3 手；第二条 sell 1 手 ⇒ 已持同向且给了 qty，受资金约束 → 拒或缩
        let opens: i64 = sum.trades.iter().map(|t| t.lots).sum();
        assert!(opens <= 3, "总开仓手数 {opens} 超过资金约束");
        assert!(
            sum.rejects
                .iter()
                .any(|r| r.reason.contains("可用资金") || r.reason.contains("开不起"))
        );
        assert!(sum.cash_final > 0.0);
        std::fs::remove_dir_all(&dir).ok();
    }

    // -----------------------------------------------------------------------
    // == 换月价差（roll_gap，2026-10-14 缺陷单 F-3 ②）==
    // -----------------------------------------------------------------------
    // 方言：装配层把 `roll_gap` 落在连续码**拼接交易日**的每一根 bar 上（当日的日末价差）。
    // 引擎必须：① 只记一次（1m/5m 下一天有几十~几百根 bar）；② 在任何成交**之前**记
    // （本 bar 上的平仓会把价差实现掉 ⇒ 记晚了只剩 0 手）；③ 无持仓/值为 0/缺列 ⇒ 一分不动。

    /// 造一个"跨换月日持有"的场景：第 1 日开多/开空，第 2 日带 `roll_gap`。
    /// 手算（乘数 10 / tick 1 / 保证金 10% / 开平各 1 元/手 / 滑点 0 / 本金 10000）：
    ///   · D1 09:00 决策 → 09:01 开盘 3000 成交 ⇒ 手续费 1，现金 9999
    ///   · D2 首根 bar 带 roll_gap = +29 ⇒ 记账 = 29 × 1 手 × 10 × dir = **290**（多 +290 / 空 −290）
    ///   · D2 收盘 3029 ⇒ 浮盈：多 +290 / 空 −290
    /// ⇒ **开 roll cost**：多仓权益 = (9999 − 290) + 290 = **9999**；空仓 = (9999 + 290) − 290 = **9999**
    ///   （两边都回到「1 万 − 手续费 1」—— 序列里那 +29 的假收益被精确抵消，这正是判据的价值）
    /// ⇒ **关 roll cost**：多仓 = 9999 + 290 = 10289（假收益留在账上）；空仓 = 9999 − 290 = 9709
    fn roll_fixture(dir: &std::path::Path, side: &str) -> (String, String, String) {
        let bars = [
            // ts_code,time,trading_day,o,h,l,c,vol,in_universe,is_main,roll_gap
            "'T1.X','2026-10-13 09:00:00','20261013',3000.0,3000.0,3000.0,3000.0,1.0,true,true,0.0",
            "'T1.X','2026-10-13 09:01:00','20261013',3000.0,3000.0,3000.0,3000.0,1.0,true,true,0.0",
            // 换月日：**每一根 bar 都带 roll_gap**（装配层就是这么落的）⇒ 只能记一次
            "'T1.X','2026-10-14 09:00:00','20261014',3029.0,3029.0,3029.0,3029.0,1.0,true,true,29.0",
            "'T1.X','2026-10-14 09:01:00','20261014',3029.0,3029.0,3029.0,3029.0,1.0,true,true,29.0",
        ];
        let dec = [&format!("'T1.X','2026-10-13 09:00:00','{side}',1,NULL,false,0")[..]];
        fixture_cols(
            dir,
            "ts_code, time, trading_day, open, high, low, close, vol, in_universe, is_main, roll_gap",
            &bars,
            &dec,
            &spec_row(),
        )
    }

    fn run_roll(dir: &std::path::Path, side: &str, on: bool) -> FutSummary {
        let (b, d, s) = roll_fixture(dir, side);
        let store = FutStore::open(&b, &d, &s).unwrap();
        assert!(store.roll_col, "bars 应被识别出 roll_gap 列");
        let mut cfg = FutCfg::default();
        cfg.slippage_ticks = 0.0;
        cfg.roll_cost = on;
        run(&store, &cfg).unwrap()
    }

    #[test]
    fn roll_gap_long_is_deducted_exactly_and_once() {
        let dir = tmpdir("rollgap_long");
        let on = run_roll(&dir, "buy", true);
        let off = run_roll(&dir, "buy", false);
        let eq = |s: &FutSummary| s.equity.last().unwrap().2;
        // 手算：29 × 1 手 × 乘数 10 × (+1) = 290
        assert!(
            (on.roll_cost_total - 290.0).abs() < 1e-9,
            "记账额应 = gap 29 × 手 1 × 乘数 10 = 290；实得 {}",
            on.roll_cost_total
        );
        assert_eq!(
            (on.roll_events, on.roll_charged),
            (1, 1),
            "换月事件只该记一次"
        );
        assert!(
            (eq(&off) - 10289.0).abs() < 1e-9,
            "关掉时权益 10289（= 1 万 − 手续费 1 + 假收益 290）；实得 {}",
            eq(&off)
        );
        assert!(
            (eq(&on) - 9999.0).abs() < 1e-9,
            "开启时权益 9999（= 1 万 − 手续费 1，假收益被抵消）；实得 {}",
            eq(&on)
        );
        assert!(
            (eq(&off) - eq(&on) - 290.0).abs() < 1e-9,
            "开/关差异必须恰好 = 290（gap×手×乘数）"
        );
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn roll_gap_short_sign_is_opposite() {
        let dir = tmpdir("rollgap_short");
        let on = run_roll(&dir, "sell", true);
        let off = run_roll(&dir, "sell", false);
        let eq = |s: &FutSummary| s.equity.last().unwrap().2;
        // 空仓：cost = 29 × 1 × 10 × (−1) = −290 ⇒ 现金**增加** 290
        assert!(
            (on.roll_cost_total + 290.0).abs() < 1e-9,
            "空仓记账应为 −290（反向展期把少给的收益加回来）；实得 {}",
            on.roll_cost_total
        );
        assert!(
            (eq(&off) - 9709.0).abs() < 1e-9,
            "关掉时 9709；实得 {}",
            eq(&off)
        );
        assert!(
            (eq(&on) - 9999.0).abs() < 1e-9,
            "开启时 9999；实得 {}",
            eq(&on)
        );
        assert!(
            (eq(&on) - eq(&off) - 290.0).abs() < 1e-9,
            "空仓方向相反：开启后权益应比关闭时**多** 290"
        );
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn roll_gap_zero_or_missing_column_is_bitwise_identical() {
        // 铁律（缺陷单原文）：`roll_gap` 缺失 / 为 0 / 未启用 ⇒ 成交、权益、绩效**逐位相同**。
        let dir = tmpdir("rollgap_zero");
        for (tag, gap) in [("值为 0", "0.0"), ("值为 NULL", "NULL")] {
            let bars = [
                format!(
                    "'T1.X','2026-10-13 09:00:00','20261013',3000.0,3000.0,3000.0,3000.0,1.0,{gap}"
                ),
                format!(
                    "'T1.X','2026-10-13 09:01:00','20261013',3000.0,3000.0,3000.0,3000.0,1.0,{gap}"
                ),
                format!(
                    "'T1.X','2026-10-14 09:00:00','20261014',3029.0,3029.0,3029.0,3029.0,1.0,{gap}"
                ),
                format!(
                    "'T1.X','2026-10-14 09:01:00','20261014',3010.0,3010.0,3010.0,3010.0,1.0,{gap}"
                ),
            ];
            let dec = ["'T1.X','2026-10-13 09:00:00','buy',1,NULL,false,0"];
            let (b, d, s) = fixture_cols(
                &dir,
                "ts_code, time, trading_day, open, high, low, close, vol, roll_gap",
                &bars.iter().map(|x| &x[..]).collect::<Vec<_>>(),
                &dec,
                &spec_row(),
            );
            let store = FutStore::open(&b, &d, &s).unwrap();
            let mut cfg = FutCfg::default();
            cfg.slippage_ticks = 0.0;
            cfg.roll_cost = true;
            let on = run(&store, &cfg).unwrap();
            cfg.roll_cost = false;
            let off = run(&store, &cfg).unwrap();
            // 逐位：用 f64::to_bits 比，而不是 |a-b| < eps（后者会放过 ulp 级差异）
            assert_eq!(
                on.cash_final.to_bits(),
                off.cash_final.to_bits(),
                "{tag}: 现金必须逐位相同"
            );
            assert_eq!(on.roll_cost_total.to_bits(), 0.0f64.to_bits());
            assert_eq!(on.roll_events, 0, "{tag}: 不该有换月事件");
            assert_eq!(on.equity.len(), off.equity.len());
            for (x, y) in on.equity.iter().zip(off.equity.iter()) {
                assert_eq!(
                    (x.1.to_bits(), x.2.to_bits(), x.3.to_bits(), x.4.to_bits()),
                    (y.1.to_bits(), y.2.to_bits(), y.3.to_bits(), y.4.to_bits()),
                    "{tag}: 权益序列必须逐位相同（{} vs {}）",
                    x.2,
                    y.2
                );
            }
            for (x, y) in on.trades.iter().zip(off.trades.iter()) {
                assert_eq!(
                    (x.lots, x.price.to_bits(), x.fee.to_bits(), x.pnl.to_bits()),
                    (y.lots, y.price.to_bits(), y.fee.to_bits(), y.pnl.to_bits())
                );
            }
        }
        // 连**列都没有**的 bars（= 加这一列之前的形态）⇒ 同样逐位相同
        let bars = [
            "'T1.X','2026-10-13 09:00:00','20261013',3000.0,3000.0,3000.0,3000.0,1.0,true",
            "'T1.X','2026-10-13 09:01:00','20261013',3000.0,3000.0,3000.0,3000.0,1.0,true",
            "'T1.X','2026-10-14 09:00:00','20261014',3029.0,3029.0,3029.0,3029.0,1.0,true",
        ];
        let dec = ["'T1.X','2026-10-13 09:00:00','buy',1,NULL,false,0"];
        let (b, d, s) = fixture(&dir, &bars, &dec, &spec_row());
        let store = FutStore::open(&b, &d, &s).unwrap();
        assert!(!store.roll_col, "无 roll_gap 列时应探测为 false");
        let mut cfg = FutCfg::default();
        cfg.slippage_ticks = 0.0;
        cfg.roll_cost = true;
        let on = run(&store, &cfg).unwrap();
        cfg.roll_cost = false;
        let off = run(&store, &cfg).unwrap();
        assert_eq!(on.cash_final.to_bits(), off.cash_final.to_bits());
        assert_eq!(on.roll_events, 0);
        std::fs::remove_dir_all(&dir).ok();
    }

    /// ① 未建模清单**按市场分派**：期货清单不许出现 A 股制度条目（缺陷单 F-3 ① 的钉子）。
    #[test]
    fn unmodeled_is_futures_specific_not_ashare() {
        let dir = tmpdir("unmodeled");
        let sum = run_roll(&dir, "buy", true);
        let all = sum.unmodeled.join("\n");
        for bad in ["新股", "10/20/20/30", "ST 状态", "行业中性", "流通市值"] {
            assert!(
                !all.contains(bad),
                "期货清单里不该有 A 股条目 {bad:?}：\n{all}"
            );
        }
        assert!(
            all.contains("涨跌停板未建模") && all.contains("当日快照"),
            "涨跌停必须写清**为什么**未建模（当日快照、无历史）：\n{all}"
        );
        assert!(
            all.contains("换月价差**已建模**") && all.contains("290.0000"),
            "换月价差要回显生效状态与金额：\n{all}"
        );
        // 关掉 ⇒ 改为"未建模"，并指出是旗标造成的（不许沉默）
        let off = run_roll(&dir, "buy", false);
        let all_off = off.unmodeled.join("\n");
        assert!(
            all_off.contains("换月价差未建模") && all_off.contains("--roll-cost off"),
            "关掉时必须显式回显未建模与原因：\n{all_off}"
        );
        // 缺列 ⇒ 指出"用装配器重跑"
        let bars = [
            "'T1.X','2026-10-13 09:00:00','20261013',3000.0,3000.0,3000.0,3000.0,1.0,true",
            "'T1.X','2026-10-13 09:01:00','20261013',3000.0,3000.0,3000.0,3000.0,1.0,true",
        ];
        let dec = ["'T1.X','2026-10-13 09:00:00','buy',1,NULL,false,0"];
        let (b, d, s) = fixture(&dir, &bars, &dec, &spec_row());
        let store = FutStore::open(&b, &d, &s).unwrap();
        let cfg = FutCfg::default();
        let sum = run(&store, &cfg).unwrap();
        let all2 = sum.unmodeled.join("\n");
        assert!(
            all2.contains("无 `roll_gap` 列"),
            "缺列要指名是列的问题、并给出重跑路径：\n{all2}"
        );
        std::fs::remove_dir_all(&dir).ok();
    }

    /// 🔴 **一天只记一次**（1m/5m 下一个换月日有几十~几百根 bar）：4 根带 gap 的 bar
    /// ⇒ `roll_events == 1`、金额只算一次 290（不是 1160）。
    #[test]
    fn roll_gap_is_charged_once_per_trading_day() {
        let dir = tmpdir("rollgap_once");
        let bars = [
            "'T1.X','2026-10-13 09:00:00','20261013',3000.0,3000.0,3000.0,3000.0,1.0,0.0",
            "'T1.X','2026-10-13 09:01:00','20261013',3000.0,3000.0,3000.0,3000.0,1.0,0.0",
            // 换月日 4 根 bar，全部带同一个 gap
            "'T1.X','2026-10-14 09:00:00','20261014',3029.0,3029.0,3029.0,3029.0,1.0,29.0",
            "'T1.X','2026-10-14 09:01:00','20261014',3029.0,3029.0,3029.0,3029.0,1.0,29.0",
            "'T1.X','2026-10-14 09:02:00','20261014',3029.0,3029.0,3029.0,3029.0,1.0,29.0",
            "'T1.X','2026-10-14 09:03:00','20261014',3029.0,3029.0,3029.0,3029.0,1.0,29.0",
        ];
        let dec = ["'T1.X','2026-10-13 09:00:00','buy',1,NULL,false,0"];
        let (b, d, s) = fixture_cols(
            &dir,
            "ts_code, time, trading_day, open, high, low, close, vol, roll_gap",
            &bars,
            &dec,
            &spec_row(),
        );
        let store = FutStore::open(&b, &d, &s).unwrap();
        let mut cfg = FutCfg::default();
        cfg.slippage_ticks = 0.0;
        let sum = run(&store, &cfg).unwrap();
        assert_eq!(
            sum.roll_events, 1,
            "4 根 bar 同属一个换月日 ⇒ 只算 1 个事件"
        );
        assert_eq!(sum.roll_charged, 1);
        assert!(
            (sum.roll_cost_total - 290.0).abs() < 1e-9,
            "只该记 290（不是 4×290 = 1160）；实得 {}",
            sum.roll_cost_total
        );
        std::fs::remove_dir_all(&dir).ok();
    }
}
