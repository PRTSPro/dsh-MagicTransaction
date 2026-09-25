//! 试跑状态输出（manage 契约 §2）：trades / positions / equity 三件套 parquet。
//!
//! - `trades.parquet`：试跑成交明细（列同最终 trades）
//! - `positions.parquet`：**持有期逐 bar** 状态（ts_code, time, date, qty, entry_price,
//!   entry_date, close）——entry_price = FIFO 剩余批次加权均价，entry_date = 最早剩余批次日期；
//!   每个「有持仓的 bar」一行（day 频即逐日；分钟频即逐桶），manage 的事件时间轴由此而来
//! - `equity.parquet`：日级 (date, cash, equity)（全精度，风控输入）
//!
//! 重放规则：某 bar 时刻先应用所有 **fill_time <= bar.time** 的成交（同刻卖先于买已在
//! 撮合序中保证），再落该 bar 的持仓行 —— 买入当根即持仓（契约：close 模式当根成交）。
use std::collections::{HashMap, VecDeque};

use duckdb::{Connection, params};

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
    dir: &str,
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
    let pos_rows = build_positions(bars_mem, trades);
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

/// 逐 bar 重放成交 → 持有期持仓行（FIFO 批次消费，均价/最早批次日期）
fn build_positions(bars_mem: &HashMap<String, Vec<Bar>>, trades: &[Trade]) -> Vec<PosRow> {
    // 成交按 code 分桶（trades 已按成交时点全局有序，桶内保持时序）
    let mut by_code: HashMap<&str, Vec<&Trade>> = HashMap::new();
    for t in trades {
        by_code.entry(t.ts_code.as_str()).or_default().push(t);
    }
    let mut out: Vec<PosRow> = Vec::new();
    for (code, fills) in &by_code {
        let Some(bars) = bars_mem.get(*code) else {
            continue;
        };
        // FIFO 批次：(成交日, 剩余量, 成交价)
        let mut batches: VecDeque<(String, i64, f64)> = VecDeque::new();
        let mut qty: i64 = 0;
        let mut fi = 0usize;
        for bar in bars {
            // 按**成交日**对齐（fill.date）：分钟频的 fill.time（如 "…09:35:00"）与日线
            // bar.time（"…"）字符串比较会错位一天；date 恒为 YYYY-MM-DD，两侧同键。
            // 日线版 fill.date == fill.time，行为不变。
            while fi < fills.len() && fills[fi].date.as_str() <= bar.date.as_str() {
                let t = fills[fi];
                if t.side == "buy" {
                    batches.push_back((t.date.clone(), t.qty, t.price));
                    qty += t.qty;
                } else {
                    let mut left = t.qty;
                    while left > 0 {
                        let Some(f) = batches.front_mut() else {
                            break; // 防御：账本不一致（正常不可达，卖出受可卖量约束）
                        };
                        let take = left.min(f.1);
                        f.1 -= take;
                        left -= take;
                        if f.1 == 0 {
                            batches.pop_front();
                        }
                    }
                    qty -= t.qty;
                }
                fi += 1;
            }
            if qty > 0 {
                let tot: i64 = batches.iter().map(|b| b.1).sum();
                let avg = if tot > 0 {
                    batches.iter().map(|b| b.1 as f64 * b.2).sum::<f64>() / tot as f64
                } else {
                    0.0
                };
                let entry_date = batches.front().map(|b| b.0.clone()).unwrap_or_default();
                out.push((
                    (*code).to_string(),
                    bar.time.clone(),
                    bar.date.clone(),
                    qty,
                    avg,
                    entry_date,
                    bar.close,
                ));
            }
        }
    }
    // 确定性输出序：时间 → 代码
    out.sort_by(|a, b| (a.1.as_str(), a.0.as_str()).cmp(&(b.1.as_str(), b.0.as_str())));
    out
}
