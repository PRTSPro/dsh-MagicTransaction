//! 期货试跑状态输出（manage 契约 · **期货版**）：trades / positions / equity 三件套。
//!
//! ## 🔴 为什么单开一份、不复用 A 股 `state.rs` 或加密 `state_crypto.rs`
//!
//! A 股三件套是 **T+1 / 整手 / 涨跌停 / 复权批次**（`qty BIGINT`、恒多头）；
//! 加密三件套是 **小数仓位 / 杠杆 / 无交易日概念**（`size DOUBLE`）。
//! 期货两者都不像：**整手 + 合约乘数 + 保证金占用 + 双向 + 平今/平昨按批次 +
//! 交易日（夜盘归下一交易日）+ 换月**。硬套任一份都会产出"看着像、语义不同"的表，
//! 下游按错语义解读就是**静默错**（本项目最忌讳的失败模式）。
//!
//! ## 列契约
//!
//! **trades.parquet**
//! `decision_time, symbol, time, trading_day, action, side, lots, price, fee,
//!  fee_approx, close_today, pnl, note`
//! - `lots` 是 **BIGINT 整手**（A 股 `qty` 也是整数但含义是**股**；加密是 `size DOUBLE`）
//! - `action` ∈ `open|add|reduce|close|roll|liquidation` —— **`roll` 是期货特有**（换月）
//! - `close_today` = 本笔走**平今**档（费率两档，见 `pf_fut`）
//! - `fee_approx` = 平今档缺档、退回平昨档计费的**近似**标记（消费侧必须知道）
//! - `trading_day`（**不是** `time` 的自然日）：夜盘 21:00 起归下一交易日 —— 聚合一律用它
//!
//! **positions.parquet**（**交易日级**：每个 `(trading_day, symbol)` 一行）
//! `trading_day, symbol, side, lots, lots_today, entry_price, entry_trading_day,
//!  mark_price, margin, unrealized`
//! - `side` ∈ `long|short`（双向；A 股无此列）
//! - `lots` 为**带符号语义的绝对手数** + `side` 表方向（**不**用负手数表示空头：
//!   下游按 `side` 分派，避免"负手数"这种要靠读代码猜的口径）
//! - `lots_today` = 该交易日开的今仓手数（其余为昨仓）；**分档判据在账本里按批次走**，
//!   这一列只作展示 —— 别用它自己重算费率
//! - `mark_price` = 该交易日**当日最后一根 bar 的收盘**（与同一日 equity 行同源同价）
//! - `margin` = 该仓按 mark 价重估的占用保证金
//!
//! **equity.parquet**
//! `trading_day, cash, equity, margin_used, unrealized`
//! - `equity = cash + unrealized`（**保证金是占用、不扣现金** —— 期货口径与股票不同）
//!
//! ## ⚠️ 与加密版一样：这是**引擎账本的快照**
//!
//! 好处是**与真实账本必然一致**（manage 要的正是这个）。独立性由**另一条路**承担：
//! 策略层跨实现对拍（`apps/strategy/tests/fut_*` / `scripts\v2\质检\期货*对拍.py`）。
//!
//! ⚠️ 行数：positions 是**交易日 × 持仓标的**（不是 bar 数），天然规模可控；
//! trades 随成交笔数增长。超大区间仍会爆量 ⇒ 保留 `MAX_STATE_ROWS` fail-closed 上限。
use duckdb::{Connection, params};

use crate::engine_fut::{FutPosSnap, FutTrade};

/// 状态三件套输出信息（回显进 `--json`）。
#[derive(Debug, Clone)]
pub struct FutStateInfo {
    pub dir: String,
    pub trades: usize,
    pub positions: usize,
    pub equity_days: usize,
}

/// 持仓行上限（交易日 × 持仓标的；正常的日线/分钟级 manage 场景远低于它）。
pub const MAX_STATE_ROWS: usize = 2_000_000;

/// 落三件套。`equity` 用引擎的 `(trading_day, cash, equity, margin_used, unrealized)`。
pub fn emit(
    trades: &[FutTrade],
    positions: &[FutPosSnap],
    equity: &[(String, f64, f64, f64, f64)],
    dir: &str,
) -> Result<FutStateInfo, String> {
    // 🔴 **唯一性断言（fail-closed）**：positions 契约是「每个交易日每个标的一行」。
    // 一旦重复（例如哪天改成逐 bar 落行而没改契约），同一 `(trading_day, symbol)`
    // 的 `mark_price`/`margin` 会互相矛盾，下游 `ctx.pos()` 取首行恰好拿到**陈旧值**
    // ⇒ 止损/保证金判据**静默错**。宁可在落盘前报错，也不写一张"看着对"的表。
    let mut seen: std::collections::HashSet<(&str, &str)> =
        std::collections::HashSet::with_capacity(positions.len());
    for p in positions {
        if !seen.insert((p.trading_day.as_str(), p.symbol.as_str())) {
            return Err(format!(
                "error: positions 快照出现重复的 (trading_day, symbol)=({}, {}) —— \
                 每个交易日每个标的只应有一行；重复会让下游 ctx.pos() 取到陈旧价",
                p.trading_day, p.symbol
            ));
        }
    }
    if positions.len() > MAX_STATE_ROWS {
        return Err(format!(
            "bad_args: --emit-state 预计输出 {} 行持仓，超过上限 {}。三条出路：\
             ① 缩小区间；② 缩小 CONFIG.universe；③ 用日线（期货 positions 是交易日级，\
             正常场景不会到这个量级 —— 到了说明标的集或区间需要收敛）。",
            positions.len(),
            MAX_STATE_ROWS
        ));
    }

    std::fs::create_dir_all(dir).map_err(|e| format!("error: 创建状态目录失败 {dir}: {e}"))?;
    let con = Connection::open_in_memory().map_err(|e| format!("error: 状态库失败: {e}"))?;

    // ---------- trades ----------
    con.execute(
        "CREATE TABLE t_out(decision_time VARCHAR, symbol VARCHAR, time VARCHAR, \
         trading_day VARCHAR, action VARCHAR, side VARCHAR, lots BIGINT, price DOUBLE, \
         fee DOUBLE, fee_approx BOOLEAN, close_today BOOLEAN, pnl DOUBLE, note VARCHAR)",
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
                t.trading_day.as_str(),
                t.action.as_str(),
                t.side.as_str(),
                t.lots,
                t.price,
                t.fee,
                t.fee_approx,
                t.close_today,
                t.pnl,
                t.note.as_str(),
            ])
            .map_err(|e| format!("error: trades 写入失败: {e}"))?;
        }
    }

    // ---------- positions ----------
    con.execute(
        "CREATE TABLE p_out(trading_day VARCHAR, symbol VARCHAR, side VARCHAR, lots BIGINT, \
         lots_today BIGINT, entry_price DOUBLE, entry_trading_day VARCHAR, mark_price DOUBLE, \
         margin DOUBLE, unrealized DOUBLE)",
        [],
    )
    .map_err(|e| format!("error: 建 positions 表失败: {e}"))?;
    {
        let mut app = con
            .appender("p_out")
            .map_err(|e| format!("error: positions appender 失败: {e}"))?;
        for p in positions {
            app.append_row(params![
                p.trading_day.as_str(),
                p.symbol.as_str(),
                p.side.as_str(),
                p.lots,
                p.lots_today,
                p.entry_price,
                p.entry_trading_day.as_str(),
                p.mark_price,
                p.margin,
                p.unrealized,
            ])
            .map_err(|e| format!("error: positions 写入失败: {e}"))?;
        }
    }

    // ---------- equity ----------
    con.execute(
        "CREATE TABLE e_out(trading_day VARCHAR, cash DOUBLE, equity DOUBLE, \
         margin_used DOUBLE, unrealized DOUBLE)",
        [],
    )
    .map_err(|e| format!("error: 建 equity 表失败: {e}"))?;
    {
        let mut app = con
            .appender("e_out")
            .map_err(|e| format!("error: equity appender 失败: {e}"))?;
        for d in equity {
            app.append_row(params![d.0.as_str(), d.1, d.2, d.3, d.4])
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

    Ok(FutStateInfo {
        dir: dir.to_string(),
        trades: trades.len(),
        positions: positions.len(),
        equity_days: equity.len(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::engine_fut::{FutPosSnap, FutTrade};

    fn trade(action: &str, lots: i64) -> FutTrade {
        FutTrade {
            decision_time: "2026-10-13 09:00:00".into(),
            symbol: "C2701.DCE".into(),
            time: "2026-10-13 09:01:00".into(),
            trading_day: "20261013".into(),
            action: action.into(),
            side: "long".into(),
            lots,
            price: 2200.0,
            fee: 1.2,
            fee_approx: false,
            close_today: action == "close",
            pnl: 0.0,
            note: String::new(),
        }
    }

    fn snap(day: &str, symbol: &str) -> FutPosSnap {
        FutPosSnap {
            trading_day: day.into(),
            symbol: symbol.into(),
            side: "long".into(),
            lots: 1,
            lots_today: 1,
            entry_price: 2200.0,
            entry_trading_day: day.into(),
            mark_price: 2210.0,
            margin: 2200.0,
            unrealized: 100.0,
        }
    }

    fn tmp_dir(tag: &str) -> std::path::PathBuf {
        let d = std::env::temp_dir().join(format!("fut_state_test_{tag}_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        d
    }

    /// 三件套落盘 + 列契约逐列核对（**用另一个连接读回来**，不是只看返回值）。
    #[test]
    fn emit_writes_three_parquet_with_contract_columns() {
        let dir = tmp_dir("ok");
        let info = emit(
            &[trade("open", 1), trade("close", 1)],
            &[snap("20261013", "C2701.DCE"), snap("20261014", "C2701.DCE")],
            &[
                ("20261013".into(), 100000.0, 100100.0, 2200.0, 100.0),
                ("20261014".into(), 100000.0, 100050.0, 0.0, 50.0),
            ],
            dir.to_str().unwrap(),
        )
        .expect("emit 应成功");
        assert_eq!((info.trades, info.positions, info.equity_days), (2, 2, 2));

        let con = Connection::open_in_memory().unwrap();
        for (name, cols, n) in [
            (
                "trades",
                vec![
                    "decision_time",
                    "symbol",
                    "time",
                    "trading_day",
                    "action",
                    "side",
                    "lots",
                    "price",
                    "fee",
                    "fee_approx",
                    "close_today",
                    "pnl",
                    "note",
                ],
                2,
            ),
            (
                "positions",
                vec![
                    "trading_day",
                    "symbol",
                    "side",
                    "lots",
                    "lots_today",
                    "entry_price",
                    "entry_trading_day",
                    "mark_price",
                    "margin",
                    "unrealized",
                ],
                2,
            ),
            (
                "equity",
                vec!["trading_day", "cash", "equity", "margin_used", "unrealized"],
                2,
            ),
        ] {
            let p = dir.join(format!("{name}.parquet"));
            let cols_got: Vec<String> = con
                .prepare(&format!(
                    "DESCRIBE SELECT * FROM read_parquet('{}')",
                    p.to_string_lossy().replace('\\', "/")
                ))
                .unwrap()
                .query_map([], |r| r.get::<_, String>(0))
                .unwrap()
                .collect::<Result<Vec<_>, _>>()
                .unwrap();
            assert_eq!(cols_got, cols, "{name} 列契约不符");
            let n_got: i64 = con
                .query_row(
                    &format!(
                        "SELECT count(*) FROM read_parquet('{}')",
                        p.to_string_lossy().replace('\\', "/")
                    ),
                    [],
                    |r| r.get(0),
                )
                .unwrap();
            assert_eq!(n_got as usize, n, "{name} 行数不符");
        }
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// **重复 `(trading_day, symbol)` 必须 fail-closed**（否则下游 ctx.pos() 取陈旧价）。
    #[test]
    fn duplicate_position_row_is_rejected() {
        let dir = tmp_dir("dup");
        let e = emit(
            &[],
            &[snap("20261013", "C2701.DCE"), snap("20261013", "C2701.DCE")],
            &[],
            dir.to_str().unwrap(),
        );
        assert!(e.is_err(), "重复行必须报错");
        assert!(e.unwrap_err().contains("重复"), "报错要指名重复键");
        let _ = std::fs::remove_dir_all(&dir);
    }
}
