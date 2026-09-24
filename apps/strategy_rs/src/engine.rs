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
}

impl Default for Cfg {
    fn default() -> Self {
        Cfg {
            capital: 1_000_000.0,
            size_fraction: 0.95,
            defer_max: 3,
            limit_tol: rules::LIMIT_TOL,
            fill_mode: FillMode::NextOpen,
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
    pub equity: Vec<(String, f64)>, // 日级 [(date, 组合权益)]
    pub cash_final: f64,
    pub pf_fees: f64,
}

struct Planned {
    d: Decision,
    fill: Option<Bar>,
    defers: u32,
    giveup: Option<String>,
}

/// 撮合主循环（A 计划 → B 排序 → C 执行）。
pub fn run(store: &Store, cfg: &Cfg) -> Result<Summary, String> {
    let decisions = store.decisions()?;
    if decisions.is_empty() {
        return Err("rejected: 决策序列里没有 buy/sell 事件".into());
    }
    // 一次载入决策涉及标的的 bar（内存二分找候选；上限 = 内存安全阀，超限报"分块属二期"）
    let bars_mem = store.load_bars_inmem(15_000_000)?;
    let empty: Vec<Bar> = Vec::new();

    // ---------- A 计划：找成交 bar（含顺延） ----------
    let mut plans: Vec<Planned> = Vec::with_capacity(decisions.len());
    for d in decisions {
        let bars = bars_mem.get(&d.ts_code).unwrap_or(&empty);
        // 二分取候选起点（String 比较与原生类型在 ISO 格式下同序）：
        // close = 决策时点即 bar 时点 → 取含当根（>=）；next_open = 严格晚于（>）
        let start = match cfg.fill_mode {
            FillMode::Close => bars.partition_point(|b| b.time.as_str() < d.time.as_str()),
            FillMode::NextOpen => bars.partition_point(|b| b.time.as_str() <= d.time.as_str()),
        };
        let cands = &bars[start..(start + cfg.defer_max as usize + 1).min(bars.len())];
        let mut fill: Option<Bar> = None;
        let mut defers = 0u32;
        let mut giveup: Option<String> = None;
        for (i, bar) in cands.iter().enumerate() {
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
                    defers = i as u32;
                    giveup = None; // 成功即清空（先前只是暂存最后失败原因）
                    break;
                }
                Some(reason) if (i as u32) < cfg.defer_max => {
                    defers = i as u32 + 1;
                    giveup = Some(reason.to_string());
                    // 继续试下一根
                }
                Some(reason) => {
                    giveup = Some(format!("{reason}（顺延 {i} 次后放序）"));
                    break;
                }
            }
        }
        if fill.is_none() && giveup.is_none() {
            giveup = Some("决策后无可用 bar（区间末端）".into());
        }
        plans.push(Planned {
            d,
            fill,
            defers,
            giveup,
        });
    }

    // ---------- B 按成交时点排序（无成交 bar 的放弃单排最后） ----------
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
            .then_with(|| a.d.time.cmp(&b.d.time))
            .then_with(|| a.d.ts_code.cmp(&b.d.ts_code))
    });

    // ---------- C 执行（统一现金池 = 单个 Pf，多标的 positions） ----------
    let fees = None::<&serde_json::Value>; // 缺省费率（与 sim_train DEFAULT 一致）
    let mut pf: Pf = sim_core::portfolio::pf_of(&json!({}), cfg.capital, fees)?;
    let mut trades: Vec<Trade> = Vec::new();
    let mut rejects: Vec<Reject> = Vec::new();
    // 每笔成功成交后的**全精度**现金快照（权益曲线用它，不用 trades 的 round 值累计）
    let mut cash_log: Vec<(String, f64)> = Vec::new();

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
        let price = match cfg.fill_mode {
            FillMode::Close => bar.close, // 当根收盘（滑点在 Pf 内）——对齐 sim_train buy/sell
            FillMode::NextOpen => bar.open, // 次根开盘（方案 §5.3 默认最保守）
        };

        if p.d.action == "buy" {
            let budget = pf.cash * cfg.size_fraction;
            let qty = ((budget / price / pf.lot as f64).floor() as i64) * pf.lot;
            if qty <= 0 {
                rejects.push(Reject {
                    decision_time: p.d.time.clone(),
                    ts_code: p.d.ts_code.clone(),
                    side: "buy".into(),
                    reason: format!(
                        "资金不足：可用 {:.2} × {:.2} 不足一手（价格 {:.4}）",
                        pf.cash, cfg.size_fraction, price
                    ),
                });
                continue;
            }
            match pf.buy(code, price, qty, &bar.time, "") {
                Ok(tr) => {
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
            match pf.sell(code, price, avail, &bar.time, "") {
                Ok(tr) => {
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

    Ok(Summary {
        trades,
        rejects,
        equity,
        cash_final,
        pf_fees,
    })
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

/// 日级权益曲线。
///
/// **现金用全精度快照（cash_log）**，不能用 trades 的 gross/fee 累计 —— 那些是
/// round 后的显示值，266 笔累计舍入会与 sim_train 的全精度 `pf.cash` 差几分
///（2026-09-24 黄金比对实测差 6 分）。持仓 qty 为整数无舍入，可直接由 trades 累计。
fn daily_equity(
    store: &Store,
    cash_log: &[(String, f64)],
    trades: &[Trade],
    cfg: &Cfg,
) -> Result<Vec<(String, f64)>, String> {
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
        out.push((day.clone(), cash + pos));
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
        let store = Store::open(&b, &d).expect("open");
        let s = run(&store, &F).expect("run");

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
            (s.equity.last().unwrap().1 - exp_cash).abs() < 0.01,
            "末点权益"
        );
        let mid = F.capital - (gross_buy + fee_buy) + qty as f64 * 11.2;
        assert!(
            (s.equity[1].1 - mid).abs() < 0.01,
            "D2 权益 {} vs 手算 {}",
            s.equity[1].1,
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
        let store = Store::open(&b, &d).expect("open");
        let s = run(&store, &cfg).expect("run");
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
        let store = Store::open(&b, &d).expect("open");
        let s = run(&store, &F).expect("run");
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
        let store = Store::open(&b, &d).expect("open");
        let s = run(&store, &F).expect("run");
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
        let store = Store::open(&b, &d).expect("open");
        let s = run(&store, &F).expect("run");
        assert_eq!(s.trades[0].defers, 1, "顺延 1 次（停牌）");
        let _ = std::fs::remove_dir_all(&dir);
    }
}
