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
use std::collections::HashMap;

use serde_json::json;
use sim_core::portfolio::Pf;
use sim_core::rules;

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
    /// 状态三件套输出信息（emit_state 时）
    pub state: Option<crate::state::StateInfo>,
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
/// 不静默回退日线（混价失真难发现，宁可显性拒单补窗）。
pub fn run(
    store: &Store,
    intraday: Option<&HashMap<String, Vec<Bar>>>,
    cfg: &Cfg,
) -> Result<Summary, String> {
    let decisions = store.decisions()?;
    if decisions.is_empty() {
        return Err("rejected: 决策序列里没有 buy/sell 事件".into());
    }
    // 一次载入决策涉及标的的 bar（内存二分找候选；上限 = 内存安全阀）
    let bars_mem = store.load_bars_inmem(15_000_000)?;
    let empty: Vec<Bar> = Vec::new();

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
            let flags = rules::bar_flags(
                bar.vol.map(|v| v as i64),
                Some(bar.close),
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
    let fees = None::<&serde_json::Value>; // 缺省费率（与 sim_train DEFAULT 一致）
    let mut pf: Pf = sim_core::portfolio::pf_of(&json!({}), cfg.capital, fees)?;
    let mut trades: Vec<Trade> = Vec::new();
    let mut rejects: Vec<Reject> = Vec::new();
    // 每笔成功成交后的**全精度**现金快照（权益曲线用它，不用 trades 的 round 值累计）
    let mut cash_log: Vec<(String, f64)> = Vec::new();
    // 撮合期净持仓（槽位判定用；与 Pf 账本独立，sim_core 零改动）
    let mut held: HashMap<String, i64> = HashMap::new();

    for p in &plans {
        // fill 是权威：有成交 bar 就执行；giveup 仅在无 fill 时作为拒单原因
        let Some(bar) = &p.fill else {
            rejects.push(Reject {
                decision_time: p.d.time.clone(),
                ts_code: p.d.ts_code.clone(),
                side: p.d.action.clone(),
                reason: p.giveup.clone().unwrap_or_else(|| "无成交".into()),
            });
            continue;
        };
        let code = p.d.ts_code.as_str();
        let fm = if p.d.action == "sell" {
            cfg.sell_fill.unwrap_or(cfg.fill_mode)
        } else {
            cfg.fill_mode
        };
        let price = match fm {
            FillMode::Close => bar.close, // 当根收盘（滑点在 Pf 内）——对齐 sim_train buy/sell
            FillMode::NextOpen => bar.open, // 次根开盘（方案 §5.3 默认最保守）
            FillMode::NextClose => bar.close, // 次根收盘（双基准的「收盘买」端）
        };

        if p.d.action == "buy" {
            // 槽位机制（--max-positions；加仓不占新槽 —— 对齐 CHESHI「已在池不重复占位」语义）
            if cfg.max_positions > 0
                && held.get(code).copied().unwrap_or(0) <= 0
                && held_count(&held) >= cfg.max_positions
            {
                rejects.push(Reject {
                    decision_time: p.d.time.clone(),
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
                            decision_time: p.d.time.clone(),
                            ts_code: p.d.ts_code.clone(),
                            side: "buy".into(),
                            reason: format!("qty 非法（须为正整数，实际 {n}）"),
                        });
                        continue;
                    }
                    let q = (n / pf.lot as i64) * pf.lot as i64;
                    if q <= 0 {
                        rejects.push(Reject {
                            decision_time: p.d.time.clone(),
                            ts_code: p.d.ts_code.clone(),
                            side: "buy".into(),
                            reason: format!("qty 非法（{n} 不足一手 {}）", pf.lot),
                        });
                        continue;
                    }
                    q
                }
                None => {
                    // frac（契约 v2 修订）= 现金比例（策略化 size）；缺省 = cfg.size_fraction
                    let budget = match p.d.frac {
                        Some(f) => {
                            if !(0.0 < f && f <= 1.0) {
                                rejects.push(Reject {
                                    decision_time: p.d.time.clone(),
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
                    let q = ((budget / price / pf.lot as f64).floor() as i64) * pf.lot as i64;
                    if q <= 0 {
                        rejects.push(Reject {
                            decision_time: p.d.time.clone(),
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
            };
            match pf.buy(code, price, qty, &bar.time, "") {
                Ok(tr) => {
                    *held.entry(p.d.ts_code.clone()).or_insert(0) += qty;
                    trades.push(trade_from(&p.d, bar, p.defers, &tr));
                    cash_log.push((bar.date.clone(), pf.cash)); // 全精度现金
                }
                Err(e) => rejects.push(Reject {
                    decision_time: p.d.time.clone(),
                    ts_code: p.d.ts_code.clone(),
                    side: "buy".into(),
                    reason: e,
                }),
            }
        } else {
            let avail = pf.sellable(code, Some(&bar.date));
            if avail <= 0 {
                rejects.push(Reject {
                    decision_time: p.d.time.clone(),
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
                                decision_time: p.d.time.clone(),
                                ts_code: p.d.ts_code.clone(),
                                side: "sell".into(),
                                reason: format!("frac 非法（须在 (0,1]，实际 {f}）"),
                            });
                            continue;
                        }
                        let q =
                            (((avail as f64) * f / pf.lot as f64).floor() as i64) * pf.lot as i64;
                        if q <= 0 {
                            rejects.push(Reject {
                                decision_time: p.d.time.clone(),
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
                            decision_time: p.d.time.clone(),
                            ts_code: p.d.ts_code.clone(),
                            side: "sell".into(),
                            reason: format!("qty 非法（须为正整数，实际 {n}）"),
                        });
                        continue;
                    }
                    let q = ((n / pf.lot as i64) * pf.lot as i64).min(avail);
                    if q <= 0 {
                        rejects.push(Reject {
                            decision_time: p.d.time.clone(),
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
                    *held.entry(p.d.ts_code.clone()).or_insert(0) -= qty;
                    trades.push(trade_from(&p.d, bar, p.defers, &tr));
                    cash_log.push((bar.date.clone(), pf.cash)); // 全精度现金
                }
                Err(e) => rejects.push(Reject {
                    decision_time: p.d.time.clone(),
                    ts_code: p.d.ts_code.clone(),
                    side: "sell".into(),
                    reason: e,
                }),
            }
        }
    }

    // ---------- 日级权益曲线（现金 = 全精度快照；持仓 = trades 的整数 qty 按日 mark） ----------
    let equity = daily_equity(store, &cash_log, &trades, cfg)?;
    let cash_final = pf.cash;
    let pf_fees = pf.total_fees;

    // ---------- 状态三件套（试跑输出，manage 契约 §2） ----------
    let state = match &cfg.emit_state {
        Some(dir) => Some(crate::state::emit(&bars_mem, &trades, &equity, dir)?),
        None => None,
    };

    Ok(Summary {
        trades,
        rejects,
        equity,
        cash_final,
        pf_fees,
        state,
    })
}

/// 撮合期持仓标的数（净 qty > 0 的标的；槽位机制用 —— 不用 Pf 内部账本，保持 sim_core 零改动）
fn held_count(held: &HashMap<String, i64>) -> usize {
    held.values().filter(|q| **q > 0).count()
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
        decision_time: d.time.clone(),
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

/// 日级权益曲线（manage 契约 §2 的权益输入：日级 (date, 现金, 权益) 三元组）。
///
/// **现金用全精度快照（cash_log）**，不能用 trades 的 gross/fee 累计 —— 那些是
/// round 后的显示值，266 笔累计舍入会与 sim_train 的全精度 `pf.cash` 差几分
///（2026-09-24 黄金比对实测差 6 分）。持仓 qty 为整数无舍入，可直接由 trades 累计。
fn daily_equity(
    store: &Store,
    cash_log: &[(String, f64)],
    trades: &[Trade],
    cfg: &Cfg,
) -> Result<Vec<(String, f64, f64)>, String> {
    let days = store.trading_days()?;
    if days.is_empty() {
        return Ok(Vec::new());
    }
    let mut cash = cfg.capital;
    let mut net: HashMap<&str, i64> = HashMap::new();
    let (mut ci, mut ti) = (0usize, 0usize);
    let mut out = Vec::with_capacity(days.len());
    for day in &days {
        while ci < cash_log.len() && cash_log[ci].0.as_str() <= day.as_str() {
            cash = cash_log[ci].1;
            ci += 1;
        }
        while ti < trades.len() && trades[ti].date.as_str() <= day.as_str() {
            let t = &trades[ti];
            let q = net.entry(t.ts_code.as_str()).or_insert(0);
            *q += if t.side == "buy" { t.qty } else { -t.qty };
            ti += 1;
        }
        let mut pos = 0.0;
        for (code, q) in &net {
            if *q != 0
                && let Some(close) = store.day_close_of(code, day)
            {
                pos += (*q as f64) * close;
            }
        }
        out.push((day.clone(), cash, cash + pos));
    }
    Ok(out)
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
    };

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
            Some(&store.load_intraday_inmem(1_000_000).unwrap()),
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
            Some(&store.load_intraday_inmem(1_000_000).unwrap()),
            &F,
        )
        .expect("run");
        assert!(s.rejects.is_empty(), "次日即应成交: {:?}", s.rejects);
        let buy = &s.trades[0];
        assert_eq!(buy.time, "2024-01-04 09:35:00");
        assert_eq!(buy.defers, 1, "同日 4 根 block 只计 1 天顺延");
        let _ = std::fs::remove_dir_all(&dir);
    }
}
