//! 加密试跑状态输出（manage 契约 · **加密版**）：trades / positions / equity 三件套
//! + `equity_bar.parquet`（P3 bar 级权益，DEF-20261204-05）。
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
//! **equity_bar.parquet**（DEF-20261204-05，2026-12-06：P3 bar 级权益）
//! `time, date, equity, cash, margin_used, unrealized`
//! - 每根 bar / 每个时刻一行（不是日频）；供 `perf.sharpe_bar` 与下游独立复算 4h 夏普
//! - 与 `equity.parquet` 同源、同口径；日频三件套的契约不变（本文件是**新增**第四件）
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
    /// `equity_bar.parquet` 行数（P3；旧版 state 没有这个文件时为 0）
    pub equity_bars: usize,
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

/// bar 级权益快照（P3，DEF-20261204-05）：每根 bar / 每个时刻一行。
#[derive(Debug, Clone)]
pub struct BarSnap {
    pub time: String,
    pub date: String,
    pub equity: f64,
    pub cash: f64,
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
    bars: &[BarSnap],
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
    // 🔴 **`leg` 列是条件落盘**（契约 v8，2026-11-08 / DEF-20261108-03）：
    //    只有**本 run 真的出现过腿**（`trades` 里至少一笔 `leg.is_some()`）时才建这一列。
    //    不启用腿账本的 run ⇒ DDL/appender/COPY 与引入本能力之前**逐字节相同**
    //    ⇒ state 的 sha256 不变（缺陷单判据④，实测证据见
    //    `工作区\腿账本_20261108\报告.md`）。这与 decisions 侧
    //    「缺列就不写该列（schema 逐字节不变）」是同一条纪律。
    let has_leg = trades.iter().any(|t| t.leg.is_some());
    let trades_ddl = if has_leg {
        "CREATE TABLE t_out(decision_time VARCHAR, symbol VARCHAR, time VARCHAR, date VARCHAR, \
         action VARCHAR, side VARCHAR, size DOUBLE, price DOUBLE, notional DOUBLE, \
         fee DOUBLE, pnl DOUBLE, note VARCHAR, leg VARCHAR)"
    } else {
        "CREATE TABLE t_out(decision_time VARCHAR, symbol VARCHAR, time VARCHAR, date VARCHAR, \
         action VARCHAR, side VARCHAR, size DOUBLE, price DOUBLE, notional DOUBLE, \
         fee DOUBLE, pnl DOUBLE, note VARCHAR)"
    };
    con.execute(trades_ddl, [])
        .map_err(|e| format!("error: 建 trades 表失败: {e}"))?;
    {
        let mut app = con
            .appender("t_out")
            .map_err(|e| format!("error: trades appender 失败: {e}"))?;
        for t in trades {
            if has_leg {
                // 缺腿的行写 NULL（不是空串）：NULL = "没声明腿"，空串 = "腿名叫空串"，
                // 两者在 SQL 里必须可区分（消费侧按 `leg IS NULL` 判"未声明"）。
                app.append_row(params![
                    t.decision_time.as_str(),
                    t.symbol.as_str(),
                    t.time.as_str(),
                    t.date.as_str(),
                    t.action.as_str(),
                    t.side.as_str(),
                    t.size,
                    t.price,
                    t.size * t.price,
                    t.fee,
                    t.pnl,
                    t.note.as_str(),
                    t.leg.as_deref(),
                ])
                .map_err(|e| format!("error: trades 写入失败（leg 模式）: {e}"))?;
                continue;
            }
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

    // ---------- equity_bar（P3，DEF-20261204-05）：每根 bar 一行 ----------
    con.execute(
        "CREATE TABLE b_out(time VARCHAR, date VARCHAR, equity DOUBLE, cash DOUBLE, \
         margin_used DOUBLE, unrealized DOUBLE)",
        [],
    )
    .map_err(|e| format!("error: 建 equity_bar 表失败: {e}"))?;
    {
        let mut app = con
            .appender("b_out")
            .map_err(|e| format!("error: equity_bar appender 失败: {e}"))?;
        for b in bars {
            app.append_row(params![
                b.time.as_str(),
                b.date.as_str(),
                b.equity,
                b.cash,
                b.margin_used,
                b.unrealized,
            ])
            .map_err(|e| format!("error: equity_bar 写入失败: {e}"))?;
        }
    }

    // 表名不能用 `name[..1]` 推导：`equity_bar` 的首字母也是 e，会与 `equity` 撞表。
    for (name, table) in [
        ("trades", "t_out"),
        ("positions", "p_out"),
        ("equity", "e_out"),
        ("equity_bar", "b_out"),
    ] {
        let path = std::path::Path::new(dir).join(format!("{name}.parquet"));
        let p = path.to_string_lossy().replace('\'', "''");
        con.execute(
            &format!("COPY (SELECT * FROM {table}) TO '{p}' (FORMAT PARQUET)"),
            [],
        )
        .map_err(|e| format!("error: 导出 {name}.parquet 失败: {e}"))?;
    }

    // 🔴 **写后读回核对**（DEF-20261110-61，2026-11-11）：与 A 股 `state.rs` 同一纪律
    // （实现共用 `crate::state::verify_parquet`，防两份核对逻辑漂移）——
    // `COPY … TO` 返回 Ok 不保证文件列契约/行数与内存账本一致；三件套是 `manage`
    // 的输入，写出残缺而 `CryptoStateInfo` 仍报内存计数 ⇒ 静默腐烂。
    // ⚠️ `leg` 列是**条件列**（契约 v8）：有腿才建，故期望列集随 `has_leg` 变化。
    if has_leg {
        crate::state::verify_parquet(
            &std::path::Path::new(dir).join("trades.parquet"),
            "trades",
            &[
                "decision_time",
                "symbol",
                "time",
                "date",
                "action",
                "side",
                "size",
                "price",
                "notional",
                "fee",
                "pnl",
                "note",
                "leg",
            ],
            trades.len(),
        )?;
    } else {
        crate::state::verify_parquet(
            &std::path::Path::new(dir).join("trades.parquet"),
            "trades",
            &[
                "decision_time",
                "symbol",
                "time",
                "date",
                "action",
                "side",
                "size",
                "price",
                "notional",
                "fee",
                "pnl",
                "note",
            ],
            trades.len(),
        )?;
    }
    crate::state::verify_parquet(
        &std::path::Path::new(dir).join("positions.parquet"),
        "positions",
        &[
            "symbol",
            "time",
            "date",
            "size",
            "direction",
            "entry_price",
            "entry_time",
            "leverage",
            "margin",
            "mark_price",
            "unrealized",
        ],
        positions.len(),
    )?;
    crate::state::verify_parquet(
        &std::path::Path::new(dir).join("equity.parquet"),
        "equity",
        &["date", "cash", "equity", "margin_used", "unrealized"],
        days.len(),
    )?;
    crate::state::verify_parquet(
        &std::path::Path::new(dir).join("equity_bar.parquet"),
        "equity_bar",
        &[
            "time",
            "date",
            "equity",
            "cash",
            "margin_used",
            "unrealized",
        ],
        bars.len(),
    )?;

    Ok(CryptoStateInfo {
        dir: dir.to_string(),
        trades: trades.len(),
        positions: positions.len(),
        equity_days: days.len(),
        equity_bars: bars.len(),
    })
}

// ══════════════════════════════════════════════════════════════════════════════
// `--emit-state` 行数硬闸 + 覆盖口（DEF-20261108-01，2026-11-08）
// ══════════════════════════════════════════════════════════════════════════════
//
// 病灶（缺陷单 §1~§4 实测）：闸值原先**只有一个写死的常量**、且估算口径是"每标 bar 数 ×
// 标的数"的**最坏情况**（真实持仓行数约为它的 28%）⇒ 15m × 58 标的 × 年窗口的精度类实验
// （manage 参考态 / 腿级归因）**在第 0 步就被拒跑**，而文案给的三条出路（缩窗口 / 换粗粒度 /
// 减标的）**全部牺牲与锚点 run 的可比性** ⇒ 不是"策略写错"，是"实验平台拒绝做这类实验"。
//
// 修法（老板 2026-11-08 批「加 env 覆盖点」）：**照抄 `input.rs::BAR_ROWS_LIMIT` 那一段** ——
// 单一解析点、非法值 fail-closed 点名、超硬上限拒、生效时 stderr 留痕；**缺省逐位不变**
// （不设环境变量时与引入覆盖口之前**逐字节相同**）。放宽的是**状态表规模保护**（内存/磁盘/
// 耗时），不是任何正确性 / 风控 / 成本口径。

/// 状态三件套行数上限（持仓行）的**缺省值**。加密 1m × 20 标的 × 2 年 ≈ 2600 万行，
/// 写出来既慢又没人看；200 万行足够覆盖"日线/1h × 数十标的 × 数年"的 manage 场景。
///
/// 🔴 **覆盖方式 = 环境变量 [`STATE_MAX_ROWS_ENV`]**（`ADATA_STATE_MAX_ROWS`，
/// DEF-20261108-01，2026-11-08 老板批）：**不设 = 本常量（逐位不变）**；设了 = 显式
/// opt-in 改闸；非法值（0 / 负数 / 非数字 / 空串 / 超 [`STATE_MAX_ROWS_HARD_MAX`]）
/// **fail-closed** 报 `bad_args`，**绝不静默回落缺省**。解析与留痕只在
/// [`parse_state_max_rows`] / [`state_max_rows`] 一处，别在别处再读这个环境变量。
pub const MAX_STATE_ROWS: usize = 2_000_000;

/// 覆盖口的环境变量名 —— **全仓唯一字面量**（连文案里的报错都引用它，改名只改这里）。
pub const STATE_MAX_ROWS_ENV: &str = "ADATA_STATE_MAX_ROWS";

/// opt-in 的**硬上限**（行）：超过它一律 `bad_args`（**不静默夹到上限** —— 夹了等于
/// 让"我要 100M"变成"给了 64M 然后静默截断"）。
///
/// 换算依据（**动 `PosSnap` 的字段必须重算** —— 单测 `state_rows_constants_are_pinned`
/// 会因此变红）：`size_of::<PosSnap>()` = 152 B（4×`String` 96 + 6×f64 48 + `i32` 4，
/// 对齐到 8）＋每行 4 个 `String` 的堆分配 ≈ 96 B ⇒ 实测口径约 **250 B/行**
/// （`STATE_ROW_BYTES_EST`；暂存 `Vec` ＋ `DuckDB` 内存表 ＋ `COPY` 峰值同时存在）。
/// 64M 行 ⇒ 约 **16 GB**，未超本机 31.9 GB 的 **85% 红线（≈27 GB）**，但已到"必须独占跑"
/// 的量级 ⇒ 再大不是"调个环境变量"能解决的，那要改引擎的落盘方式（边收边写 / 按标的分块），
/// 属另开的单。
pub const STATE_MAX_ROWS_HARD_MAX: usize = 64_000_000;

/// 状态行的**每行字节估算**（内存口径，`RSS ≈ 行数 × 本值`）—— 文案与播报共用一处，
/// 免得三处文案各估一个数。依据见 [`STATE_MAX_ROWS_HARD_MAX`]。
pub const STATE_ROW_BYTES_EST: usize = 250;

/// 状态行数阀的**来源**（留痕的两态：`default` / `env`）。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum StateMaxRowsSource {
    /// 常量缺省（未设环境变量 ⇒ 与引入覆盖口之前**逐位相同**）
    Default,
    /// 环境变量显式覆盖
    Env,
}

impl StateMaxRowsSource {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Default => "default",
            Self::Env => "env",
        }
    }
}

/// 状态行数阀的**生效值**（值 + 来源 + 原始串）。
///
/// 为什么要"来源"而不只是"值"：缺省 2000000 与 `ADATA_STATE_MAX_ROWS=2000000` 数值相同、
/// 语义不同（后者是有人显式指定过）。只记数值 ⇒ 事后无法分辨"这一轮放宽过没有"。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct StateMaxRowsLimit {
    /// 生效上限（行）
    pub limit: usize,
    pub source: StateMaxRowsSource,
    /// 环境变量**原始串**（`source=Default` 时 None）—— 留痕不靠"复原猜"
    pub env_raw: Option<String>,
}

impl Default for StateMaxRowsLimit {
    fn default() -> Self {
        Self {
            limit: MAX_STATE_ROWS,
            source: StateMaxRowsSource::Default,
            env_raw: None,
        }
    }
}

impl StateMaxRowsLimit {
    /// 机器可读留痕（**缺省也写**）。
    pub fn to_json(&self) -> serde_json::Value {
        serde_json::json!({
            "limit": self.limit,
            "source": self.source.as_str(),
            "default": MAX_STATE_ROWS,
            "max": STATE_MAX_ROWS_HARD_MAX,
            "env": STATE_MAX_ROWS_ENV,
            "env_raw": self.env_raw,
        })
    }

    /// 人可读播报（stderr）—— **只在环境变量生效时**打；进程内最多一次。
    ///
    /// `WARN:` 前缀不是花样：`apps/strategy/pipeline.py::_run_exe` 只转发以 `WARN:`
    /// 开头的引擎 stderr 行，别的会**静默丢掉** ⇒ 不带前缀的播报在
    /// `python -m strategy backtest` 这条主路径上根本到不了人眼。
    fn announce(&self) {
        if self.source != StateMaxRowsSource::Env {
            return;
        }
        static ONCE: std::sync::Once = std::sync::Once::new();
        let verb = if self.limit > MAX_STATE_ROWS {
            "放宽"
        } else if self.limit < MAX_STATE_ROWS {
            "收紧"
        } else {
            "显式指定（与缺省同值）"
        };
        let gb = self.limit as f64 * STATE_ROW_BYTES_EST as f64 / 1e9; // 口径见 STATE_ROW_BYTES_EST
        let msg = format!(
            "WARN: {}={:?} 已生效 ⇒ --emit-state 行数阀 {verb}为 {} 行（缺省 {MAX_STATE_ROWS}，\
             硬上限 {STATE_MAX_ROWS_HARD_MAX}；按 ~{STATE_ROW_BYTES_EST} B/行 ≈ {gb:.2} GB 常驻内存 + 数百 MB parquet）。\
             放宽的是**状态表规模保护**、不是正确性判据：先跑 `python scripts\\v2\\内存守卫.py --check`，\
             且不要与别的重活并发。机器可读留痕：{}",
            STATE_MAX_ROWS_ENV,
            self.env_raw.as_deref().unwrap_or(""),
            self.limit,
            self.to_json()
        );
        ONCE.call_once(|| eprintln!("{msg}"));
    }
}

/// **纯函数**解析（不读环境、不打 stderr）—— 单测全压在这一层，覆盖每条非法分支。
///
/// `raw` = 环境变量的值（`None` = 未设置）。判据（全部 `bad_args`，**不静默回落缺省**）：
/// 空串 / 负数 / 非纯十进制数字 / `0` / 超过 [`STATE_MAX_ROWS_HARD_MAX`]。
/// 允许首尾空白（shell 里 `VAR=" 8000000 "` 是常见误写，去掉空白后语义明确）；
/// **不接受** `+`、下划线、十六进制、小数、单位（`8M`）—— "看起来像数字"的写法
/// 一旦猜，就会有人以为生效了而其实没有。
pub fn parse_state_max_rows(raw: Option<&str>) -> Result<StateMaxRowsLimit, String> {
    let Some(s) = raw else {
        return Ok(StateMaxRowsLimit::default());
    };
    let t = s.trim();
    if t.is_empty() {
        return Err(format!(
            "bad_args: {STATE_MAX_ROWS_ENV} 为空（值 {s:?}）—— 空值既不是「未设置」也不是行数。\
             要么给它一个正整数（如 8000000），要么把该环境变量整个删掉（删掉 = 缺省 {MAX_STATE_ROWS}）。\
             按缺省静默回落会让「我明明设了」与「设了没生效」无法区分，故此处 fail-closed。"
        ));
    }
    if t.starts_with('-') {
        return Err(format!(
            "bad_args: {STATE_MAX_ROWS_ENV}={s:?} 是负数 —— 行数上限须为正整数（如 8000000）"
        ));
    }
    if !t.bytes().all(|b| b.is_ascii_digit()) {
        return Err(format!(
            "bad_args: {STATE_MAX_ROWS_ENV}={s:?} 不是十进制正整数（只接受 0-9 数字；\
             不接受正负号/下划线/十六进制/小数/单位，如 8000000）"
        ));
    }
    let v: u64 = t.parse().map_err(|_| {
        format!("bad_args: {STATE_MAX_ROWS_ENV}={s:?} 超出 u64 可表示范围（行数上限没那么大）")
    })?;
    if v == 0 {
        return Err(format!(
            "bad_args: {STATE_MAX_ROWS_ENV}=0 无意义 —— 0 会让任何一次 --emit-state 都被拒\
             （行数上限须 ≥ 1）"
        ));
    }
    if v > STATE_MAX_ROWS_HARD_MAX as u64 {
        return Err(format!(
            "bad_args: {STATE_MAX_ROWS_ENV}={v} 超过硬上限 {STATE_MAX_ROWS_HARD_MAX} 行 —— \
             按 ~{STATE_ROW_BYTES_EST} B/行 约 {:.1} GB 常驻内存（本机 31.9 GB，85% 红线 ≈ 27 GB）；\
             更大的状态表要靠边收边写的落盘改造，不是调大这个变量。",
            v as f64 * STATE_ROW_BYTES_EST as f64 / 1e9
        ));
    }
    Ok(StateMaxRowsLimit {
        limit: v as usize,
        source: StateMaxRowsSource::Env,
        env_raw: Some(s.to_string()),
    })
}

/// 持仓快照的**行数预估**（emit_state 前用它拦"1m × 多标的 × 长区间"的爆炸）。
///
/// 为什么需要：A 股那版同样逐 bar 输出，但 A 股 trial 通常只跑日线；
/// 加密 1m × 20 标的 × 2 年是 **2600 万行**级 —— 写出来既慢又没人看。
/// 超限时**显式报错并给出四条出路**，不静默截断（截断的状态表会让 manage 静默错判）。
///
/// 🔴 文案**前 ③ 条与引入覆盖口之前逐字节相同**（缺陷单 §6-③「同一文案」；判据 =
/// 单测 `gate_message_keeps_original_prefix` 断言旧文案是新文案的**前缀**）。
/// 第 ④ 条是覆盖口本身：缺陷单 §5 反方考量 2 明确要求"文案里要给量级提示"，
/// 否则用户仍然只看到三条牺牲口径的出路。
pub fn check_scale(bars_per_symbol: usize, symbols: usize, limit: usize) -> Result<(), String> {
    let est = bars_per_symbol.saturating_mul(symbols);
    if est > limit {
        let est_gb = est as f64 * STATE_ROW_BYTES_EST as f64 / 1e9;
        return Err(format!(
            "bad_args: --emit-state 预计输出 {est} 行持仓（{symbols} 标的 × {bars_per_symbol} bar），\
             超过上限 {limit}。加密逐 bar 输出在大区间/细粒度下会爆量。三条出路：\
             ① 缩小 --bars 的区间；② 用更粗的粒度（1m→1h→1d）；\
             ③ 缩小 CONFIG.universe 的标的数。\
             ④ 若这批状态确实要（manage 参考态 / 腿级归因等精度类实验），显式放宽本闸：\
             {STATE_MAX_ROWS_ENV}=<行数>（缺省 {MAX_STATE_ROWS}，硬上限 {STATE_MAX_ROWS_HARD_MAX}）\
             —— 放宽的是**状态表规模保护**、不是正确性判据；按 ~{STATE_ROW_BYTES_EST} B/行 估，{est} 行 ≈ \
             {est_gb:.2} GB 常驻内存 + 数百 MB parquet，先跑 `python scripts\\v2\\内存守卫.py --check`。"
        ));
    }
    Ok(())
}

/// 纯函数版闸门：`raw` = 环境变量原始串（`None` = 未设置）⇒ 解析 + 判闸，**不碰环境**。
///
/// 单测全压这一层（edition 2024 下 `std::env::set_var` 是 unsafe 且进程级共享，
/// 并行测试会互相污染 —— 同 `input.rs::BAR_ROWS_LIMIT` 的分层）：
/// 覆盖"覆盖点生效"与"非法值 fail-closed"两类判据，见 `state_max_rows_accepts_valid_env`
/// 与 `state_max_rows_rejects_every_bad_value`。
pub fn check_scale_with(
    raw: Option<&str>,
    bars_per_symbol: usize,
    symbols: usize,
) -> Result<StateMaxRowsLimit, String> {
    let lim = parse_state_max_rows(raw)?;
    check_scale(bars_per_symbol, symbols, lim.limit)?;
    Ok(lim)
}

/// 读环境变量**原始串**（`None` = 未设置）—— `--emit-state` 行数阀的**唯一环境读取点**。
///
/// 非 UTF-8 的值**也** fail-closed：`std::env::var` 的 `Err(NotUnicode)` 若当"未设置"
/// 处理，就是一个静默回落缺省的洞（有人用 UTF-16 存的注册表变量就会命中）。
fn state_max_rows_raw() -> Result<Option<String>, String> {
    match std::env::var(STATE_MAX_ROWS_ENV) {
        Ok(s) => Ok(Some(s)),
        Err(std::env::VarError::NotPresent) => Ok(None),
        Err(std::env::VarError::NotUnicode(v)) => Err(format!(
            "bad_args: {STATE_MAX_ROWS_ENV} 的值不是合法 UTF-8（{v:?}）—— \
             拒绝按「未设置」处理（那会静默回落缺省 {MAX_STATE_ROWS}）；请改成纯数字或删掉该变量"
        )),
    }
}

/// 生产入口：读环境 → 解析 → 判闸 → 留痕（`engine_crypto` 的 `--emit-state` 分支只调它）。
///
/// 组合关系与 `input.rs::bar_rows_limit` 同构：**读环境**（[`state_max_rows_raw`]）→
/// **解析 + 判闸**（纯函数 [`check_scale_with`]，再往下是 [`parse_state_max_rows`] /
/// [`check_scale`]）→ **留痕**（`announce`）。纯函数层都能单测；环境那一段的实测证据在
/// 缺陷单目录与清理报告里（真起 `strategy.exe`、真设 env、看 rc 与产物）。
pub fn check_emit_scale(
    bars_per_symbol: usize,
    symbols: usize,
) -> Result<StateMaxRowsLimit, String> {
    let raw = state_max_rows_raw()?;
    let lim = check_scale_with(raw.as_deref(), bars_per_symbol, symbols)?;
    lim.announce();
    Ok(lim)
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

// ══════════════════════════════════════════════════════════════════════════════
// 判据（DEF-20261108-01 §6）—— 由门禁「Rust 四环 test」域（`build.py test --release`）执行
// ══════════════════════════════════════════════════════════════════════════════
//
// ⚠️ 这一层**只测纯函数**（`parse_state_max_rows` / `check_scale_with` / `check_scale`），
// 不碰环境变量：edition 2024 下 `std::env::set_var` 是 unsafe 且进程级共享，cargo 测试
// 并行跑时会把环境泄漏给别的用例（同 `input.rs` bars 阀的分层）。
// **环境 → 阀**那条链的实测证据在缺陷单 `工作区\缺陷单\20261108-01\` 与
// `工作区\缺陷单清理_20261108\01_报告.md`（真起 strategy.exe、真设 env、看 rc 与产物）。
#[cfg(test)]
mod tests {
    use super::*;

    /// 缺陷单 §6-③ 引用的**旧文案**（出单时实测原文，逐字节抄自 `证据_stderr.txt` 的
    /// `[bad_args]` 行去掉 Python 侧 `回测失败` 前缀）。判据 = 它必须是新文案的**前缀**。
    const ORIG_MSG: &str = concat!(
        "bad_args: --emit-state 预计输出 2789568 行持仓（58 标的 × 48096 bar），超过上限 2000000。",
        "加密逐 bar 输出在大区间/细粒度下会爆量。三条出路：",
        "① 缩小 --bars 的区间；② 用更粗的粒度（1m→1h→1d）；",
        "③ 缩小 CONFIG.universe 的标的数。"
    );

    /// 常量钉子（**能变红**）：缺省 / 硬上限 / 变量名 / `PosSnap` 行宽 —— 改任一 ⇒ 红。
    #[test]
    fn state_rows_constants_are_pinned() {
        assert_eq!(
            MAX_STATE_ROWS, 2_000_000,
            "缺省就是 2,000,000（不许顺手调大 —— 放宽必须走 ADATA_STATE_MAX_ROWS 显式 opt-in）"
        );
        assert_eq!(STATE_MAX_ROWS_HARD_MAX, 64_000_000);
        assert_eq!(STATE_MAX_ROWS_ENV, "ADATA_STATE_MAX_ROWS");
        // 行宽换算是 STATE_ROW_BYTES_EST 的依据 —— PosSnap 加字段/换类型就先在这里红
        use std::mem::size_of;
        assert_eq!(size_of::<String>(), 24, "String 布局变了，换算要重做");
        assert_eq!(
            size_of::<PosSnap>(),
            152,
            "PosSnap 布局变了 ⇒ STATE_ROW_BYTES_EST 的 250 B/行 换算失效，请重算并改注释"
        );
        assert_eq!(STATE_ROW_BYTES_EST, 250);
    }

    /// 未设置 ⇒ **常量缺省**，且 source=default（"这一轮没放宽"事后可判）
    #[test]
    fn state_max_rows_default_when_unset() {
        let lim = parse_state_max_rows(None).expect("未设置必须成功");
        assert_eq!(lim.limit, MAX_STATE_ROWS);
        assert_eq!(lim.source, StateMaxRowsSource::Default);
        assert_eq!(lim.env_raw, None);
        // 缺省只有一处来源：Default::default() 与解析结果必须相等
        assert_eq!(StateMaxRowsLimit::default(), lim);
        let j = lim.to_json();
        assert_eq!(j["limit"], MAX_STATE_ROWS);
        assert_eq!(j["source"], "default");
        assert_eq!(j["env_raw"], serde_json::Value::Null);
        assert_eq!(j["env"], STATE_MAX_ROWS_ENV);
        assert_eq!(j["max"], STATE_MAX_ROWS_HARD_MAX);
    }

    /// 合法覆盖（缺陷单 §6-② 的 `8,000,000` 就是这一条）⇒ source=env + 原始串留痕
    #[test]
    fn state_max_rows_accepts_valid_env() {
        let lim = parse_state_max_rows(Some("8000000")).expect("正整数字符串必须成功");
        assert_eq!(lim.limit, 8_000_000);
        assert_eq!(lim.source, StateMaxRowsSource::Env);
        assert_eq!(lim.env_raw.as_deref(), Some("8000000"));
        assert_eq!(lim.to_json()["source"], "env");
        // 首尾空白放行（shell 里 `VAR=" 8000000 "` 的常见误写，语义明确）
        assert_eq!(
            parse_state_max_rows(Some(" 8000000 ")).unwrap().limit,
            8_000_000
        );
        // 1 与硬上限本身都合法（边界闭区间）；**比缺省更严**也合法（收紧不受限）
        assert_eq!(parse_state_max_rows(Some("1")).unwrap().limit, 1);
        assert_eq!(
            parse_state_max_rows(Some(&STATE_MAX_ROWS_HARD_MAX.to_string()))
                .unwrap()
                .limit,
            STATE_MAX_ROWS_HARD_MAX
        );
        // 与缺省同值：值相同但**来源不同**（"显式指定过"这件事必须留痕）
        let eq = parse_state_max_rows(Some("2000000")).unwrap();
        assert_eq!(eq.limit, MAX_STATE_ROWS);
        assert_eq!(eq.source, StateMaxRowsSource::Env);
    }

    /// 非法值一律 fail-closed 报 `bad_args`（**不静默回落缺省、不静默夹到上限**）——
    /// 逐条点名为什么被拒 + 必须点名环境变量（缺陷单 §6-③ 的 `abc` 在这一组里）。
    #[test]
    fn state_max_rows_rejects_every_bad_value() {
        let cases: [(&str, &str); 9] = [
            ("0", "=0 无意义"),
            ("-1", "是负数"),
            ("-8000000", "是负数"),
            ("abc", "不是十进制正整数"),       // 缺陷单 §6-③ 点名的那个值
            ("8M", "不是十进制正整数"),        // 单位后缀
            ("8_000_000", "不是十进制正整数"), // 下划线分隔
            ("+8000000", "不是十进制正整数"),  // 带符号
            ("8000.5", "不是十进制正整数"),    // 小数
            ("", "为空"),
        ];
        for (raw, needle) in cases {
            let e = match parse_state_max_rows(Some(raw)) {
                Ok(v) => panic!("{raw:?} 必须被拒，却解析成 {:?}", v),
                Err(e) => e,
            };
            assert!(
                e.starts_with("bad_args:"),
                "{raw:?} 的错误须以 bad_args: 开头，实际: {e}"
            );
            assert!(
                e.contains(needle),
                "{raw:?} 的文案须含 {needle:?}（说清为什么被拒），实际: {e}"
            );
            // 必须点名环境变量：否则用户不知道是哪个变量在拦他
            assert!(
                e.contains(STATE_MAX_ROWS_ENV),
                "{raw:?} 的文案须点名变量名，实际: {e}"
            );
        }
        // 纯空白 = 空值同款（不是"未设置"）
        assert!(
            parse_state_max_rows(Some("   ")).is_err(),
            "纯空白须按空值拒"
        );
        // 超硬上限：文案必须点名"硬上限"与那个数（不静默夹到上限）
        let e = parse_state_max_rows(Some("64000001")).expect_err("超硬上限必须被拒");
        assert!(
            e.contains(&STATE_MAX_ROWS_HARD_MAX.to_string()),
            "须点名硬上限值: {e}"
        );
        assert!(e.contains("硬上限"), "须说明是硬上限: {e}");
        // u64 溢出（32 位数字）—— 不能被当成 0 或静默截断
        let e = parse_state_max_rows(Some("99999999999999999999999999999999999999"))
            .expect_err("溢出 u64 必须被拒");
        assert!(e.starts_with("bad_args:"), "溢出也要 bad_args，实际: {e}");
        // 被拒时**不许**返回一个"夹具默认值" —— 上面都是 Err，这里再钉一次类型语义
        assert!(parse_state_max_rows(Some("abc")).is_err());
    }

    /// 缺陷单 §6-③「同一文案」：旧文案必须是新文案的**前缀**（第 ④ 条只能追加在后）。
    #[test]
    fn gate_message_keeps_original_prefix() {
        let e = check_scale(48_096, 58, MAX_STATE_ROWS).expect_err("缺省闸必须拒 2,789,568 行");
        assert!(
            e.starts_with(ORIG_MSG),
            "旧文案必须逐字节保持为前缀（缺陷单 §6-③）。\n实际: {e}"
        );
        // 第 ④ 条必须给出覆盖点与量级（缺陷单 §5 反方考量 2：文案里要给量级提示）
        assert!(e.contains(STATE_MAX_ROWS_ENV), "文案须点名覆盖点: {e}");
        assert!(e.contains("内存守卫.py"), "文案须给出放宽前的自检命令: {e}");
        assert!(e.contains("硬上限"), "文案须说明覆盖点也有硬上限: {e}");
        // 上限值随生效值变化（缺省 2000000 → 显式 8M 后文案里的数也要跟着变）
        let e2 = check_scale(9_000_000, 1, 8_000_000).expect_err("900 万 > 800 万必须拒");
        assert!(e2.contains("超过上限 8000000"), "实际: {e2}");
        // 未超限 ⇒ Ok（逐位不产生任何输出）
        assert!(check_scale(48_096, 58, 8_000_000).is_ok());
        assert!(check_scale(0, 0, MAX_STATE_ROWS).is_ok(), "零规模必须放行");
    }

    /// 缺陷单 §6-② 的算术复算：同一窗口在**缺省闸下被拒**、在 `8,000,000` 下**放行**。
    /// （`48_096 bar × 58 标的 = 2,789,568`，出单实测值；全窗 `109_056 × 58` 同族。）
    #[test]
    fn gate_passes_defect_window_only_with_override() {
        let (bars, syms) = (48_096usize, 58usize);
        assert_eq!(bars * syms, 2_789_568, "缺陷单 §2 的读数");
        // 缺省：拒，且文案与出单时同源
        let e = check_scale_with(None, bars, syms)
            .expect_err("缺省必须拒：2,789,568 > 2,000,000（出单时 rc=2）");
        assert!(
            e.contains("预计输出 2789568 行持仓（58 标的 × 48096 bar）"),
            "{e}"
        );
        // 显式 8,000,000：放行 + 来源留痕 = env
        let lim = check_scale_with(Some("8000000"), bars, syms)
            .expect("ADATA_STATE_MAX_ROWS=8000000 必须放行（缺陷单 §6-②）");
        assert_eq!(lim.limit, 8_000_000);
        assert_eq!(lim.source, StateMaxRowsSource::Env);
        // 全窗（2024-02-01 ~ 2026-10-30）也在 8M 之内 ⇒ 长窗实验不再是死路
        assert!(
            check_scale_with(Some("8000000"), 109_056, 58).is_ok(),
            "全窗 6,325,248 行也须放行"
        );
        // 但闸门本身仍有效：8,000,000 挡得住 8,000,001
        assert!(check_scale_with(Some("8000000"), 8_000_001, 1).is_err());
        // 非法值在**闸门层**也 fail-closed（不是"解析失败就放过"）
        assert!(
            check_scale_with(Some("abc"), 1, 1).is_err(),
            "非法值必须在闸门层被拒"
        );
    }

    /// **接线钉子（能变红）**：`--emit-state` 闸口必须走覆盖口。
    ///
    /// 为什么用源码钉子而不是集成测试：`engine_crypto::run` 需要整套 parquet 夹具，
    /// crates 内单测起不来；而这条接线一旦被改回常量，覆盖点就**静默失效** ——
    /// 那正是本缺陷的原始形态（`check_scale(…, MAX_STATE_ROWS)`）。删掉覆盖点 ⇒ 本用例红。
    #[test]
    fn gate_call_site_uses_override_not_const() {
        const ENGINE: &str = include_str!("engine_crypto.rs");
        assert!(
            ENGINE.contains("crate::state_crypto::check_emit_scale("),
            "engine_crypto.rs 的 --emit-state 闸口必须调用 state_crypto::check_emit_scale() —— \
             否则 ADATA_STATE_MAX_ROWS 形同虚设（DEF-20261108-01 的原始形态）"
        );
        assert!(
            !ENGINE.contains("crate::state_crypto::MAX_STATE_ROWS)"),
            "闸口不许直接传 MAX_STATE_ROWS 常量 —— 那会绕过覆盖点"
        );
        // 生产入口本身必须经唯一解析点（环境变量只许在一处读，且在 check_emit_scale 链路里）
        const THIS: &str = include_str!("state_crypto.rs");
        // 用 concat! 拼出探针，免得**本行自己**也被数进去（自匹配陷阱）
        assert_eq!(
            THIS.matches(concat!("std", "::env::var(")).count(),
            1,
            "环境变量只许在 state_max_rows_raw() 一处读取（单一解析点）"
        );
        assert!(THIS.contains("pub fn check_emit_scale("));
    }

    fn tmp_dir(tag: &str) -> std::path::PathBuf {
        let d = std::env::temp_dir().join(format!("crypto_state_{tag}_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        d
    }

    fn pos(sym: &str) -> PosSnap {
        PosSnap {
            symbol: sym.into(),
            time: "2026-10-13 15:00:00".into(),
            date: "2026-10-13".into(),
            size: 1.0,
            direction: 1,
            entry_price: 100.0,
            entry_time: "2026-10-01 00:00:00".into(),
            leverage: 3.0,
            margin: 33.33,
            mark_price: 101.0,
            unrealized: 1.0,
        }
    }

    /// **正例**：三件套 + `equity_bar.parquet` 落盘后能读回，且**无腿** run 的 trades
    /// 列集恰好 12 列（走写后读回；`leg` 是条件列 —— 列集错一位就红）。
    #[test]
    fn emit_writes_three_parquet_and_reads_them_back() {
        let dir = tmp_dir("ok");
        let info = emit(
            &[],
            &[pos("BTCUSDT")],
            &[DaySnap {
                date: "2026-10-13".into(),
                cash: 100000.0,
                equity: 100100.0,
                margin_used: 33.33,
                unrealized: 1.0,
            }],
            &[BarSnap {
                time: "2026-10-13 15:00:00".into(),
                date: "2026-10-13".into(),
                equity: 100100.0,
                cash: 100000.0,
                margin_used: 33.33,
                unrealized: 1.0,
            }],
            dir.to_str().unwrap(),
        )
        .expect("emit 应成功");
        assert_eq!(
            (
                info.trades,
                info.positions,
                info.equity_days,
                info.equity_bars
            ),
            (0, 1, 1, 1)
        );
        for name in ["trades", "positions", "equity", "equity_bar"] {
            assert!(
                dir.join(format!("{name}.parquet")).exists(),
                "{name}.parquet 必须落盘"
            );
        }
        // 无腿 ⇒ 12 列（13 列那条只在该 run 真出现过腿时成立）
        crate::state::verify_parquet(
            &dir.join("trades.parquet"),
            "trades",
            &[
                "decision_time",
                "symbol",
                "time",
                "date",
                "action",
                "side",
                "size",
                "price",
                "notional",
                "fee",
                "pnl",
                "note",
            ],
            0,
        )
        .expect("无腿 run 的 trades 必须是 12 列");
        let _ = std::fs::remove_dir_all(&dir);
    }
}
