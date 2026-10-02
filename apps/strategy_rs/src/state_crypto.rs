//! 加密试跑状态输出（manage 契约 · **加密版**）：trades / positions / equity 三件套。
//!
//! ## 🔴 为什么单开一份、不复用 A 股 `state.rs`
//!
//! A 股三件套的列语义是 **T+1 / 整手 / 涨跌停 / 复权批次**：
//! `qty BIGINT`（整股）、**无 `direction`**（恒多头）、`entry_price` 要按除权除息乘数
//! 调整 FIFO 批次。加密是 **小数仓位 / 可做空 / 无涨跌停 / 无复权** —— 硬套会产出
//! 一张"看着像 A 股、实则语义不同"的表，下游按 A 股语义解读就是**静默错**
//! （正是本项目最忌讳的失败模式）。
//!
//! ## 列契约（与 A 股的差异逐条列明）
//!
//! **trades.parquet**
//! `decision_time, symbol, time, date, action, side, size, price, notional, fee, pnl, note`
//! - `symbol`（**不是** `ts_code`）—— 加密标的不是 ts_code，改名让误用立刻暴露
//! - `action` ∈ `open|increase|reduce|close|liquidation`（A 股只有 buy/sell 的 `side`）
//! - `size` 是 **DOUBLE**（小数仓位；A 股 `qty BIGINT`）
//! - **无 `defers`** —— 加密 7×24 无停牌涨跌停，不存在"顺延"概念
//!
//! **positions.parquet**（**持有期逐 bar** 一行）
//! `symbol, time, date, size, direction, entry_price, entry_time, leverage, margin,
//! mark_price, unrealized`
//! - `direction` ∈ `long|short` —— **加密特有**；A 股恒多头故无此列
//! - `mark_price` = 该 bar 收盘。⚠️ 策略侧用 `mark_price vs entry_price` 做止损/止盈
//!   判定时**必须带方向**：多头亏在价跌、空头亏在价涨
//! - `margin` = 该仓锁定的保证金（`size × entry_price / leverage`）
//! - **无除权除息调整** —— 加密没有复权概念
//!
//! **equity.parquet**
//! `date, cash, equity, margin_used, unrealized`
//! - 比 A 股多 `margin_used` / `unrealized` —— 加密有杠杆与浮盈浮亏，
//!   风控只看 cash/equity 会漏掉"保证金占用逼近上限"
//!
//! ## ⚠️ 本文件是**引擎账本的快照**，不是独立重放
//!
//! A 股那版 `build_positions` 是**从成交重放**（独立于引擎内部状态）。加密这边
//! 方向翻转 + 部分平仓 + 强平的重放复杂度高、收益低，故改为**引擎逐 bar 快照** ——
//! 好处是**与真实账本必然一致**（manage 要的正是这个）。
//!
//! **独立性由另一条路承担**：`apps/strategy/tests/test_crypto_xcheck.py` 的
//! `returns_oracle` 跨实现对拍（净值路径逐点 ≤1e-9）。
use std::collections::BTreeMap;

use duckdb::{Connection, params};

use crate::engine_crypto::CryptoTrade;

/// 状态三件套输出信息（回显进 `--json`）。
#[derive(Debug, Clone)]
pub struct CryptoStateInfo {
    pub dir: String,
    pub trades: usize,
    pub positions: usize,
    pub equity_days: usize,
}

/// 持仓快照（引擎逐 bar 收集；仅在 `emit_state` 时收集，不占常态内存）。
#[derive(Debug, Clone)]
pub struct PosSnap {
    pub symbol: String,
    pub time: String,
    pub date: String,
    pub size: f64,
    /// +1 多 / -1 空
    pub direction: i32,
    pub entry_price: f64,
    pub entry_time: String,
    pub leverage: f64,
    pub margin: f64,
    pub mark_price: f64,
    pub unrealized: f64,
}

/// 日级权益快照（比 A 股多两列，见模块注释）。
#[derive(Debug, Clone)]
pub struct DaySnap {
    pub date: String,
    pub cash: f64,
    pub equity: f64,
    pub margin_used: f64,
    pub unrealized: f64,
}

fn dir_name(d: i32) -> &'static str {
    if d >= 0 { "long" } else { "short" }
}

/// 输出三件套到 `dir`（自动创建目录）。
pub fn emit(
    trades: &[CryptoTrade],
    positions: &[PosSnap],
    days: &[DaySnap],
    dir: &str,
) -> Result<CryptoStateInfo, String> {
    // 🔴 **唯一性断言**（2026-10-02 全项目审查加的纵深防御）：
    // `positions` 契约是「持有期逐 bar 一行」，即 `(time, symbol)` 必须唯一。
    // 一旦出现重复（引擎曾逐 bar 对**全部**持仓落行 → 3 标的膨胀 3.0×），
    // 同一 `(symbol,time)` 的 `mark_price` 会互相矛盾，而下游
    // `managed_crypto.ctx.pos()` 取 `iloc[0]` 恰好拿到**陈旧值** ⇒ 止损判据静默错。
    // 宁可在落盘前 fail-closed，也不要写出一张"看着对、其实自相矛盾"的表。
    let mut seen: std::collections::HashSet<(&str, &str)> =
        std::collections::HashSet::with_capacity(positions.len());
    for p in positions {
        if !seen.insert((p.time.as_str(), p.symbol.as_str())) {
            return Err(format!(
                "error: positions 快照出现重复的 (time, symbol)=({}, {}) —— \
                 同一时刻每个标的只应有一行；重复会让下游 ctx.pos() 取到陈旧价",
                p.time, p.symbol
            ));
        }
    }

    std::fs::create_dir_all(dir).map_err(|e| format!("error: 创建状态目录失败 {dir}: {e}"))?;
    let con = Connection::open_in_memory().map_err(|e| format!("error: 状态库失败: {e}"))?;

    // ---------- trades ----------
    con.execute(
        "CREATE TABLE t_out(decision_time VARCHAR, symbol VARCHAR, time VARCHAR, date VARCHAR, \
         action VARCHAR, side VARCHAR, size DOUBLE, price DOUBLE, notional DOUBLE, \
         fee DOUBLE, pnl DOUBLE, note VARCHAR)",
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
                t.symbol.as_str(),
                t.time.as_str(),
                t.date.as_str(),
                t.action.as_str(),
                t.side.as_str(),
                t.size,
                t.price,
                t.size * t.price, // notional：名义成交额（加密按名义计费，A 股按股数）
                t.fee,
                t.pnl,
                t.note.as_str(),
            ])
            .map_err(|e| format!("error: trades 写入失败: {e}"))?;
        }
    }

    // ---------- positions ----------
    con.execute(
        "CREATE TABLE p_out(symbol VARCHAR, time VARCHAR, date VARCHAR, size DOUBLE, \
         direction VARCHAR, entry_price DOUBLE, entry_time VARCHAR, leverage DOUBLE, \
         margin DOUBLE, mark_price DOUBLE, unrealized DOUBLE)",
        [],
    )
    .map_err(|e| format!("error: 建 positions 表失败: {e}"))?;
    {
        let mut app = con
            .appender("p_out")
            .map_err(|e| format!("error: positions appender 失败: {e}"))?;
        for p in positions {
            app.append_row(params![
                p.symbol.as_str(),
                p.time.as_str(),
                p.date.as_str(),
                p.size,
                dir_name(p.direction),
                p.entry_price,
                p.entry_time.as_str(),
                p.leverage,
                p.margin,
                p.mark_price,
                p.unrealized,
            ])
            .map_err(|e| format!("error: positions 写入失败: {e}"))?;
        }
    }

    // ---------- equity ----------
    con.execute(
        "CREATE TABLE e_out(date VARCHAR, cash DOUBLE, equity DOUBLE, \
         margin_used DOUBLE, unrealized DOUBLE)",
        [],
    )
    .map_err(|e| format!("error: 建 equity 表失败: {e}"))?;
    {
        let mut app = con
            .appender("e_out")
            .map_err(|e| format!("error: equity appender 失败: {e}"))?;
        for d in days {
            app.append_row(params![
                d.date.as_str(),
                d.cash,
                d.equity,
                d.margin_used,
                d.unrealized,
            ])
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

    Ok(CryptoStateInfo {
        dir: dir.to_string(),
        trades: trades.len(),
        positions: positions.len(),
        equity_days: days.len(),
    })
}

/// 状态三件套行数上限（持仓行）。加密 1m × 20 标的 × 2 年 ≈ 2600 万行，
/// 写出来既慢又没人看；200 万行足够覆盖"日线/1h × 数十标的 × 数年"的 manage 场景。
pub const MAX_STATE_ROWS: usize = 2_000_000;

/// 持仓快照的**行数预估**（emit_state 前用它拦"1m × 多标的 × 长区间"的爆炸）。
///
/// 为什么需要：A 股那版同样逐 bar 输出，但 A 股 trial 通常只跑日线；
/// 加密 1m × 20 标的 × 2 年是 **2600 万行**级 —— 写出来既慢又没人看。
/// 超限时**显式报错并给出三条出路**，不静默截断（截断的状态表会让 manage 静默错判）。
pub fn check_scale(bars_per_symbol: usize, symbols: usize, limit: usize) -> Result<(), String> {
    let est = bars_per_symbol.saturating_mul(symbols);
    if est > limit {
        return Err(format!(
            "bad_args: --emit-state 预计输出 {est} 行持仓（{symbols} 标的 × {bars_per_symbol} bar），\
             超过上限 {limit}。加密逐 bar 输出在大区间/细粒度下会爆量。三条出路：\
             ① 缩小 --bars 的区间；② 用更粗的粒度（1m→1h→1d）；\
             ③ 缩小 CONFIG.universe 的标的数。"
        ));
    }
    Ok(())
}

/// 按 (时间, 标的) 归并快照 —— 输出序确定，便于逐位复现与对拍。
pub fn sort_snaps(snaps: &mut [PosSnap]) {
    snaps.sort_by(|a, b| {
        (a.time.as_str(), a.symbol.as_str()).cmp(&(b.time.as_str(), b.symbol.as_str()))
    });
}

/// 便捷：把引擎的 `positions`（BTreeMap<symbol, Pos>）转成快照行。
pub fn snap_from_positions(
    positions: &BTreeMap<String, sim_core::pf_crypto::Pos>,
    time: &str,
    date: &str,
    marks: &BTreeMap<String, f64>,
) -> Vec<PosSnap> {
    positions
        .iter()
        .map(|(sym, p)| {
            let mark = marks.get(sym).copied().unwrap_or(p.entry_price);
            PosSnap {
                symbol: sym.clone(),
                time: time.to_string(),
                date: date.to_string(),
                size: p.size,
                direction: p.direction,
                entry_price: p.entry_price,
                entry_time: p.entry_time.clone(),
                leverage: p.leverage,
                margin: p.margin,
                mark_price: mark,
                // 与 `PfCrypto::unrealized` **同一个公式**（`direction × size × (mark − entry)`）
                // —— 不另立口径，否则状态表与账本会各说各话
                unrealized: p.direction as f64 * p.size * (mark - p.entry_price),
            }
        })
        .collect()
}
