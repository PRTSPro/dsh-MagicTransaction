//! 试跑状态输出（manage 契约 §2）：trades / positions / equity 三件套 parquet。
//!
//! - `trades.parquet`：试跑成交明细（列同最终 trades）
//! - `positions.parquet`：**持有期逐 bar** 状态（ts_code, time, date, qty, entry_price,
//!   entry_date, close）——entry_price = FIFO 剩余批次加权均价，entry_date = 最早剩余批次日期；
//!   每个「有持仓的 bar」一行（day 频即逐日；分钟频即逐桶），manage 的事件时间轴由此而来。
//!   `close` = 该 bar 的**原始价**收盘（撮合视图；bars 无 raw_* 列时回退信号价）—— 持仓市值是
//!   绝对量口径，且与 entry_price（成交价 = 原始价）同源，策略侧 `close vs entry_price` 的
//!   止损/止盈比值才成立（复权价与真实价混算会失真）
//! - `equity.parquet`：日级 (date, cash, equity)（全精度，风控输入）
//!
//! 重放规则：某 bar 时刻先应用所有 **fill_time <= bar.time** 的成交（同刻卖先于买已在
//! 撮合序中保证），再落该 bar 的持仓行 —— 买入当根即持仓（契约：close 模式当根成交）。
//!
//! **除权除息（2026-09-29）**：除权日的 bar 之前先按 `AppliedCa` 调整批次股数与成本
//! （与引擎 `Pf` 同一乘数）—— 否则 entry_price 停留在除权前、close 是除权后，
//! 策略侧 `close vs entry_price` 的止损/止盈比值会凭空失真（10 送 10 直接判成腰斩）。
//! 无事件时乘数不参与乘法 → 与本改造前逐位一致。
use std::collections::{HashMap, VecDeque};

use duckdb::{Connection, params};

use crate::ca::AppliedCa;
use crate::engine::Trade;
use crate::input::Bar;

#[derive(Debug, Clone)]
pub struct StateInfo {
    pub dir: String,
    pub trades: usize,
    pub positions: usize,
    pub equity_days: usize,
}

/// 输出三件套到 dir（自动创建目录）。
pub fn emit(
    bars_mem: &HashMap<String, Vec<Bar>>,
    trades: &[Trade],
    day_state: &[(String, f64, f64)],
    applied: &[AppliedCa],
    dir: &str,
    initial: &[(String, String, f64, f64)],
) -> Result<StateInfo, String> {
    std::fs::create_dir_all(dir).map_err(|e| format!("error: 创建状态目录失败 {dir}: {e}"))?;
    let con = Connection::open_in_memory().map_err(|e| format!("error: 状态库失败: {e}"))?;

    // ---------- trades ----------
    con.execute(
        "CREATE TABLE t_out(decision_time VARCHAR, ts_code VARCHAR, time VARCHAR, date VARCHAR, \
         side VARCHAR, qty BIGINT, price DOUBLE, gross DOUBLE, fee DOUBLE, pnl DOUBLE, \
         defers BIGINT, note VARCHAR)",
        [],
    )
    .map_err(|e| format!("error: 建 trades 表失败: {e}"))?;
    {
        let mut app = con
            .appender("t_out")
            .map_err(|e| format!("error: trades appender 失败: {e}"))?;
        for t in trades {
            app.append_row(params![
                t.decision_time.as_str(),
                t.ts_code.as_str(),
                t.time.as_str(),
                t.date.as_str(),
                t.side.as_str(),
                t.qty,
                t.price,
                t.gross,
                t.fee,
                t.pnl,
                t.defers as i64,
                t.note.as_str(),
            ])
            .map_err(|e| format!("error: trades 写入失败: {e}"))?;
        }
    }

    // ---------- positions（逐 bar 重放） ----------
    let pos_rows = build_positions(bars_mem, trades, applied, initial);
    con.execute(
        "CREATE TABLE p_out(ts_code VARCHAR, time VARCHAR, date VARCHAR, qty BIGINT, \
         entry_price DOUBLE, entry_date VARCHAR, close DOUBLE)",
        [],
    )
    .map_err(|e| format!("error: 建 positions 表失败: {e}"))?;
    {
        let mut app = con
            .appender("p_out")
            .map_err(|e| format!("error: positions appender 失败: {e}"))?;
        for (code, time, date, qty, entry_price, entry_date, close) in &pos_rows {
            app.append_row(params![
                code.as_str(),
                time.as_str(),
                date.as_str(),
                *qty,
                *entry_price,
                entry_date.as_str(),
                *close,
            ])
            .map_err(|e| format!("error: positions 写入失败: {e}"))?;
        }
    }

    // ---------- equity ----------
    con.execute(
        "CREATE TABLE e_out(date VARCHAR, cash DOUBLE, equity DOUBLE)",
        [],
    )
    .map_err(|e| format!("error: 建 equity 表失败: {e}"))?;
    {
        let mut app = con
            .appender("e_out")
            .map_err(|e| format!("error: equity appender 失败: {e}"))?;
        for (date, cash, equity) in day_state {
            app.append_row(params![date.as_str(), *cash, *equity])
                .map_err(|e| format!("error: equity 写入失败: {e}"))?;
        }
    }

    for name in ["trades", "positions", "equity"] {
        let path = std::path::Path::new(dir).join(format!("{name}.parquet"));
        let p = path.to_string_lossy().replace('\'', "''");
        con.execute(
            &format!(
                "COPY (SELECT * FROM {}_out) TO '{p}' (FORMAT PARQUET)",
                &name[..1]
            ),
            [],
        )
        .map_err(|e| format!("error: 导出 {name}.parquet 失败: {e}"))?;
    }

    Ok(StateInfo {
        dir: dir.to_string(),
        trades: trades.len(),
        positions: pos_rows.len(),
        equity_days: day_state.len(),
    })
}

type PosRow = (String, String, String, i64, f64, String, f64);

/// 逐 bar 重放成交 → 持有期持仓行（FIFO 批次消费，均价/最早批次日期）。
///
/// `applied` 只装**有持仓**时落定的除权除息（引擎判定，含配股是否参与）—— 本函数按
/// (标的, 除权日) 在当日任何成交之前调整批次：`qty ×= qty_scale`、`price ×= cost_scale`
/// （与 `Pf` 同一乘数，故 entry_price 与引擎账本同源）。
fn build_positions(
    bars_mem: &HashMap<String, Vec<Bar>>,
    trades: &[Trade],
    applied: &[AppliedCa],
    initial: &[(String, String, f64, f64)],
) -> Vec<PosRow> {
    // 成交按 code 分桶（trades 已按成交时点全局有序，桶内保持时序）
    let mut by_code: HashMap<&str, Vec<&Trade>> = HashMap::new();
    for t in trades {
        by_code.entry(t.ts_code.as_str()).or_default().push(t);
    }
    // 🔴 段初持仓（P3 续跑）：本段没有任何成交的标的也必须出现在 positions 里，
    //    否则 `manage` 在第二段看不到上一段买的票（2026-10-19 实测事故）。
    //    这里先把它们的 code 补进桶（空成交表），下面按 initial 植入批次。
    let mut init_by_code: HashMap<&str, Vec<&(String, String, f64, f64)>> = HashMap::new();
    for lot in initial {
        init_by_code.entry(lot.0.as_str()).or_default().push(lot);
        by_code.entry(lot.0.as_str()).or_default();
    }
    // 除权除息按 code 分桶（applied 已按 (ex_date, ts_code) 升序 → 桶内按除权日升序）
    let mut ca_by_code: HashMap<&str, Vec<&AppliedCa>> = HashMap::new();
    for a in applied {
        ca_by_code.entry(a.ts_code.as_str()).or_default().push(a);
    }
    let mut out: Vec<PosRow> = Vec::new();
    for (code, fills) in &by_code {
        let Some(bars) = bars_mem.get(*code) else {
            continue;
        };
        let cas = ca_by_code.get(*code).map(Vec::as_slice).unwrap_or(&[]);
        // FIFO 批次：(成交日, 剩余量, 成交价)；股数 f64（送转后可为小数股，见 ca.rs）
        let mut batches: VecDeque<(String, f64, f64)> = VecDeque::new();
        let mut qty: f64 = 0.0;
        // 段初持仓（P3 续跑）：本段起点就带着的批次，先于本段任何成交植入
        if let Some(lots) = init_by_code.get(*code) {
            for lot in lots.iter() {
                batches.push_back((lot.1.clone(), lot.2, lot.3));
                qty += lot.2;
            }
        }
        let mut fi = 0usize;
        let mut ai = 0usize;
        for bar in bars {
            // 除权日：当日任何成交之前调整批次（成本与股数同乘 —— 总成本不变）
            while ai < cas.len() && cas[ai].ex_date.as_str() <= bar.date.as_str() {
                let a = cas[ai];
                for b in batches.iter_mut() {
                    b.1 *= a.qty_scale;
                    b.2 *= a.cost_scale;
                }
                qty *= a.qty_scale; // 持仓总量同步（不能只改批次，否则持仓行股数不动）
                ai += 1;
            }
            // 按**成交日**对齐（fill.date）：分钟频的 fill.time（如 "…09:35:00"）与日线
            // bar.time（"…"）字符串比较会错位一天；date 恒为 YYYY-MM-DD，两侧同键。
            // 日线版 fill.date == fill.time，行为不变。
            while fi < fills.len() && fills[fi].date.as_str() <= bar.date.as_str() {
                let t = fills[fi];
                if t.side == "buy" {
                    batches.push_back((t.date.clone(), t.qty as f64, t.price));
                    qty += t.qty as f64;
                } else {
                    let mut left = t.qty as f64;
                    while left > 0.0 {
                        let Some(f) = batches.front_mut() else {
                            break; // 防御：账本不一致（正常不可达，卖出受可卖量约束）
                        };
                        let take = left.min(f.1);
                        f.1 -= take;
                        left -= take;
                        if f.1 <= 0.0 {
                            batches.pop_front();
                        }
                    }
                    qty -= t.qty as f64;
                }
                fi += 1;
            }
            if qty > 0.0 {
                let tot: f64 = batches.iter().map(|b| b.1).sum();
                let avg = if tot > 0.0 {
                    batches.iter().map(|b| b.1 * b.2).sum::<f64>() / tot
                } else {
                    0.0
                };
                let entry_date = batches.front().map(|b| b.0.clone()).unwrap_or_default();
                out.push((
                    (*code).to_string(),
                    bar.time.clone(),
                    bar.date.clone(),
                    // 股数输出取整（A 股持仓是整数股；送转的小数部分按四舍五入落定）
                    qty.round() as i64,
                    avg,
                    entry_date,
                    // 持仓 mark 价 = 撮合视图收盘（有 raw_* 用原始价；无则回退信号价 = 旧行为）
                    bar.exec_close(),
                ));
            }
        }
    }
    // 确定性输出序：时间 → 代码
    out.sort_by(|a, b| (a.1.as_str(), a.0.as_str()).cmp(&(b.1.as_str(), b.0.as_str())));
    out
}
