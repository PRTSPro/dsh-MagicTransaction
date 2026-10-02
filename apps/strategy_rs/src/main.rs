//! strategy —— 策略层 CLI（阶段 3 撮合引擎）。
//!
//! 契约（方案 v2）：
//! - `backtest`：决策序列 + bar 快照 → 撮合 → 交易明细/权益/绩效（--json 走 envelope，schema=1）
//! - 人机双接口（硬性约定一）：默认人读表格，`--json` 机器接口，二者同一数据源
//! - 退出码：0 成功 / 1 业务拒绝 / 2 用法错误 / 3 内部错误（对齐 sim_train）
//!
//! 手写参数解析（不引 clap —— 项目惯例）；依赖只有 duckdb（features 同 md_tools，零冷编）。
#![allow(linker_messages)] // MSVC link.exe stdout noise
mod ca;
mod emit;
mod engine;
mod input;
mod pool;
mod state;

use std::process::ExitCode;

use serde_json::json;
use sim_core::fmt::group_fixed;

use crate::engine::{Cfg, FillMode};
use crate::input::Store;

const USAGE: &str = "\
strategy —— A-data 策略层（阶段 3：撮合引擎）

用法：
  strategy backtest --bars <bars.parquet> --decisions <decisions.parquet>
                    [--capital N] [--size-fraction F] [--defer-max N] [--limit-tol T]
                    [--fill-mode next_open|next_close|close] [--sell-fill next_open|next_close|close] [--max-positions N]
                    [--xdxr <目录|parquet>] [--no-xdxr]
                    [--trial --emit-state <dir>] [--top N] [--json]
  strategy pool <子命令> [--json]    股票池独立区块（ducklake_pools）—— 详情 strategy pool --help

参数：
  --bars          bar 快照 parquet（必需列：ts_code,time,open,high,low,close,vol,amount；额外列放行。
                  可选 raw_open/raw_high/raw_low/raw_close = 原始价（双视图 bars=lake2）——
                  有则撮合价/涨跌停/市值走原始价，无则回退 open/close = 旧行为）
  --bars-intraday 分钟成交快照（可选，双快照模式）：成交 bar 查找走它（决策 time 须为
                  分钟刻度），权益/prev_close/持仓重放仍走 --bars 日线快照；快照须已按
                  决策日期窗窗口化导出
  --decisions     决策序列 parquet（策略运行器 run_to_parquet 产出：ts_code,time,signal,action,note；
                  可选 qty 列 = 显式股数，manage 契约 v2 —— 缺列/NULL 即旧语义）
  --capital       初始资金（默认 1000000）
  --size-fraction 每次买入投入现金比例（默认 0.95；卖出 = 卖该标的全部可卖）——qty 缺省时生效
  --defer-max     停牌/涨跌停顺延上限（默认 3；对齐 sim_train 时设 0 —— 它是拒单不是顺延）
  --limit-tol     涨跌停判定容差（默认 0.002，对齐 sim_train）
  --fill-mode     成交时点：next_open（默认，次根开盘）| next_close（次根收盘，择时双基准的
                  「收盘买」端）| close（当根收盘，**对齐 sim_train**）
  --max-positions 持仓槽位上限（机制：0=不限；数字由策略给 —— 加仓不占新槽）
  --xdxr          除权除息事件表（目录或单个 .parquet；默认 F:\\A-data\\parquet_v2\\xdxr）：
                  除权日开盘前调整持仓（分红入现金 / 配股（现金不足放弃）/ 送转翻股数摊薄成本），
                  当日涨跌停基准用除权参考价 —— 不开则除权日持仓会凭空跳空
  --no-xdxr       关闭除权除息会计层（等价于事件表不存在：旧行为逐位一致）
  --trial         试跑标记（须配合 --emit-state；**不改变撮合行为**，只在 --json 里回显
                  trial=true 供调用方区分试跑/终跑 —— 真正的试跑语义由调用方传
                  `--capital`/`--size-fraction`/`--max-positions` 决定，见 pipeline.py）
  --emit-state    状态三件套输出目录（trades/positions/equity parquet —— manage 契约 §2）
  --top           人读输出展示的前 N 笔交易（默认 20）
  --json          机器接口（envelope schema=1）

口径：费用/T+1/停牌涨跌停/绩效全部来自 sim_core（与 sim_train 同一实现，防口径分裂）。
时序：全部决策按成交时点排序；**同刻卖先于买**（契约 v2 —— 先释放现金与可卖量）。

示例：
  strategy backtest --bars snap/bars_30min.parquet --decisions snap/dec.parquet --json
";

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let Some(cmd) = args.first().map(String::as_str) else {
        eprintln!("{USAGE}");
        return ExitCode::from(2);
    };
    match cmd {
        "backtest" => cmd_backtest(&args[1..]),
        "pool" => pool::cmd_pool(&args[1..]),
        "help" | "--help" | "-h" => {
            println!("{USAGE}");
            ExitCode::SUCCESS
        }
        other => {
            let (code, ec) = emit::classify(&format!("bad_args: 未知子命令 {other}"));
            eprintln!(
                "{}",
                emit::fail(
                    "help",
                    code,
                    &format!("未知子命令 {other}（strategy --help）")
                )
            );
            ExitCode::from(ec)
        }
    }
}

struct BacktestArgs {
    bars: String,
    /// 分钟成交快照（可选；双快照模式 —— 成交 bar 查找走它，其余仍用日线 bars）
    bars_intraday: String,
    decisions: String,
    capital: f64,
    size_fraction: f64,
    defer_max: u32,
    limit_tol: f64,
    fill_mode: FillMode,
    sell_fill: Option<FillMode>,
    top: usize,
    json: bool,
    max_positions: usize,
    trial: bool,
    emit_state: String,
    /// 除权除息事件表（目录或单文件；空串 = 关闭会计层）
    xdxr: String,
}

fn cmd_backtest(args: &[String]) -> ExitCode {
    let command = "backtest";
    // 子命令级 --help（2026-10-01 全项目 review 补齐）：此前 `strategy backtest --help`
    // 报「未知参数 --help」rc=2 —— AGENTS.md 的「子命令级 --help 可用（退出 0）」当时只
    // 覆盖 md_tools，而本二进制是回测的机器入口，缺 --help 会让 Agent 只能靠猜参数。
    if args.iter().any(|a| a == "-h" || a == "--help") {
        print!("{USAGE}");
        return ExitCode::SUCCESS;
    }
    match parse_backtest(args) {
        Err(e) => {
            let (code, ec) = emit::classify(&e);
            let msg = e.split_once(':').map(|(_, m)| m.trim()).unwrap_or(&e);
            // 2026-10-01 全项目 review #31：解析失败时**拿不到 a.json**（Args 没构造出来），
            // 原先一律 eprintln → `--json` 调用方在 stdout 上读不到 envelope（只剩空输出），
            // 与 CLI接口规范「--json 时 envelope 走 stdout」冲突。改为按 argv 里**是否出现
            // --json** 分流（成功路径仍按 a.json）。非 json 时保持 stderr（人读语义不变）。
            if args.iter().any(|x| x == "--json") {
                println!("{}", emit::fail(command, code, msg));
            } else {
                eprintln!("{}", emit::fail(command, code, msg));
            }
            ExitCode::from(ec)
        }
        Ok(a) => match run_backtest(&a) {
            Ok(data) => {
                if a.json {
                    println!("{}", emit::ok(command, &data));
                } else {
                    println!("{}", human_view(&data, a.top));
                }
                ExitCode::SUCCESS
            }
            Err(e) => {
                let (code, ec) = emit::classify(&e);
                let msg = e.split_once(':').map(|(_, m)| m.trim()).unwrap_or(&e);
                if a.json {
                    println!("{}", emit::fail(command, code, msg));
                } else {
                    eprintln!("[{code}] {msg}");
                }
                ExitCode::from(ec)
            }
        },
    }
}

fn parse_backtest(args: &[String]) -> Result<BacktestArgs, String> {
    let mut a = BacktestArgs {
        bars: String::new(),
        bars_intraday: String::new(),
        decisions: String::new(),
        capital: 1_000_000.0,
        size_fraction: 0.95,
        defer_max: 3,
        limit_tol: sim_core::rules::LIMIT_TOL,
        fill_mode: FillMode::NextOpen,
        sell_fill: None,
        top: 20,
        json: false,
        max_positions: 0,
        trial: false,
        emit_state: String::new(),
        // 默认吃标准事件表；表不存在时引擎静默降级为"无事件"（旧回测行为不变）
        xdxr: crate::ca::DEFAULT_DIR.to_string(),
    };
    let mut i = 0usize;
    let take = |i: &mut usize, name: &str| -> Result<String, String> {
        *i += 1;
        args.get(*i)
            .cloned()
            .ok_or_else(|| format!("bad_args: {name} 缺少值"))
    };
    while i < args.len() {
        let k = args[i].as_str();
        match k {
            "--bars" => a.bars = take(&mut i, "--bars")?,
            "--decisions" => a.decisions = take(&mut i, "--decisions")?,
            "--capital" => {
                let v = take(&mut i, "--capital")?;
                a.capital = v
                    .parse()
                    .map_err(|_| format!("bad_args: --capital 非数字: {v}"))?;
            }
            "--size-fraction" => {
                let v = take(&mut i, "--size-fraction")?;
                a.size_fraction = v
                    .parse()
                    .map_err(|_| format!("bad_args: --size-fraction 非数字: {v}"))?;
                if !(0.0..=1.0).contains(&a.size_fraction) {
                    return Err(format!("bad_args: --size-fraction 须在 [0,1]: {v}"));
                }
            }
            "--defer-max" => {
                let v = take(&mut i, "--defer-max")?;
                a.defer_max = v
                    .parse()
                    .map_err(|_| format!("bad_args: --defer-max 非整数: {v}"))?;
            }
            "--limit-tol" => {
                let v = take(&mut i, "--limit-tol")?;
                a.limit_tol = v
                    .parse()
                    .map_err(|_| format!("bad_args: --limit-tol 非数字: {v}"))?;
            }
            "--fill-mode" => {
                let v = take(&mut i, "--fill-mode")?;
                a.fill_mode = match v.as_str() {
                    "next_open" => FillMode::NextOpen,
                    "next_close" => FillMode::NextClose,
                    "close" => FillMode::Close,
                    other => {
                        return Err(format!(
                            "bad_args: --fill-mode 须为 next_open|next_close|close: {other}"
                        ));
                    }
                };
            }
            "--sell-fill" => {
                let v = take(&mut i, "--sell-fill")?;
                a.sell_fill = Some(match v.as_str() {
                    "next_open" => FillMode::NextOpen,
                    "next_close" => FillMode::NextClose,
                    "close" => FillMode::Close,
                    other => {
                        return Err(format!(
                            "bad_args: --sell-fill 须为 next_open|next_close|close: {other}"
                        ));
                    }
                });
            }
            "--bars-intraday" => {
                a.bars_intraday = take(&mut i, "--bars-intraday")?;
            }
            "--top" => {
                let v = take(&mut i, "--top")?;
                a.top = v
                    .parse()
                    .map_err(|_| format!("bad_args: --top 非整数: {v}"))?;
            }
            "--max-positions" => {
                let v = take(&mut i, "--max-positions")?;
                a.max_positions = v
                    .parse()
                    .map_err(|_| format!("bad_args: --max-positions 非整数: {v}"))?;
            }
            "--trial" => a.trial = true,
            "--emit-state" => a.emit_state = take(&mut i, "--emit-state")?,
            "--xdxr" => a.xdxr = take(&mut i, "--xdxr")?,
            "--no-xdxr" => a.xdxr = String::new(),
            "--json" => a.json = true,
            other if other.starts_with('-') => {
                return Err(format!("bad_args: 未知参数 {other}"));
            }
            other => return Err(format!("bad_args: 未预期的位置参数 {other}")),
        }
        i += 1;
    }
    if a.bars.is_empty() {
        return Err("bad_args: 缺少 --bars".into());
    }
    if a.decisions.is_empty() {
        return Err("bad_args: 缺少 --decisions".into());
    }
    if a.capital <= 0.0 {
        return Err("bad_args: --capital 须为正".into());
    }
    if a.trial && a.emit_state.is_empty() {
        return Err("bad_args: --trial 须配合 --emit-state <dir>".into());
    }
    Ok(a)
}

fn run_backtest(a: &BacktestArgs) -> Result<serde_json::Value, String> {
    let intraday_path = if a.bars_intraday.is_empty() {
        None
    } else {
        Some(a.bars_intraday.as_str())
    };
    let store = Store::open_ex(&a.bars, &a.decisions, intraday_path)?;
    let intraday = match intraday_path {
        None => None,
        Some(_) => Some(store.load_intraday_inmem(15_000_000)?),
    };
    let cfg = Cfg {
        capital: a.capital,
        size_fraction: a.size_fraction,
        defer_max: a.defer_max,
        limit_tol: a.limit_tol,
        fill_mode: a.fill_mode,
        sell_fill: a.sell_fill,
        max_positions: a.max_positions,
        emit_state: if a.emit_state.is_empty() {
            None
        } else {
            Some(a.emit_state.clone())
        },
        // 空串 = --no-xdxr（关闭会计层）；路径不存在由 ca::load 静默降级
        xdxr: if a.xdxr.is_empty() {
            None
        } else {
            Some(a.xdxr.clone())
        },
    };
    let s = engine::run(&store, intraday.as_ref(), &cfg)?;

    let eq_vals: Vec<f64> = s.equity.iter().map(|(_, _, v)| *v).collect();
    let m = sim_core::perf::metrics(&eq_vals, a.capital);

    // 交易统计（与绩效互补：胜率/盈亏比属"交易口径"，仍由本层基于明细算，不与 sim_train 报表冲突）
    let mut wins = 0.0;
    let mut losses = 0.0;
    let mut sells = 0.0;
    for t in &s.trades {
        if let Some(p) = t.pnl {
            sells += 1.0;
            if p > 0.0 {
                wins += 1.0;
            } else {
                losses += 1.0;
            }
        }
    }

    let trades_json: Vec<serde_json::Value> = s
        .trades
        .iter()
        .map(|t| {
            json!({
                "decision_time": t.decision_time, "ts_code": t.ts_code, "time": t.time,
                "date": t.date, "side": t.side, "qty": t.qty,
                "price": sim_core::fmt::round_n(t.price, 6),
                "gross": sim_core::fmt::round_n(t.gross, 2),
                "fee": sim_core::fmt::round_n(t.fee, 2),
                "pnl": t.pnl.map(|v| sim_core::fmt::round_n(v, 2)),
                "defers": t.defers, "note": t.note,
            })
        })
        .collect();
    let rejects_json: Vec<serde_json::Value> = s
        .rejects
        .iter()
        .map(|r| {
            json!({"decision_time": r.decision_time, "ts_code": r.ts_code,
                   "side": r.side, "reason": r.reason})
        })
        .collect();
    let equity_json: Vec<serde_json::Value> = s
        .equity
        .iter()
        .map(|(d, _, v)| json!([d, sim_core::fmt::round_n(*v, 4)]))
        .collect();

    let state_json = s.state.as_ref().map(|st| {
        json!({"dir": st.dir, "trades": st.trades, "positions": st.positions,
               "equity_days": st.equity_days})
    });
    let final_eq = eq_vals.last().copied().unwrap_or(a.capital);
    // 除权除息会计层可观测账（验收看 corporate_actions_applied / pei_skipped）
    let ca = &s.ca;
    let ca_json = json!({
        "corporate_actions_applied": ca.applied,
        "events_loaded": ca.events_loaded,
        "dividends": sim_core::fmt::round_n(ca.dividends, 2),
        "send_shares": sim_core::fmt::round_n(ca.send_shares, 4),
        "pei_applied": ca.pei_applied,
        "pei_shares": sim_core::fmt::round_n(ca.pei_shares, 4),
        "pei_cash": sim_core::fmt::round_n(ca.pei_cash, 2),
        "pei_skipped": ca.pei_skipped,
        "path": ca.path,
    });
    Ok(json!({
        "config": {"capital": a.capital, "size_fraction": a.size_fraction,
                   "defer_max": a.defer_max, "limit_tol": a.limit_tol,
                   "max_positions": a.max_positions, "trial": a.trial,
                   "xdxr": a.xdxr},
        "perf": {
            "total_return": sim_core::fmt::round_n(m.total_return, 6),
            "annualized": sim_core::fmt::round_n(m.annualized, 6),
            "max_drawdown": sim_core::fmt::round_n(m.max_drawdown, 6),
            "sharpe": sim_core::fmt::round_n(m.sharpe, 4),
            "annual_days": m.annual_days, "obs": m.obs,
        },
        "stats": {
            "decisions": (s.trades.len() + s.rejects.len()) as u64,
            "trades": s.trades.len() as u64,
            "rejects": s.rejects.len() as u64,
            "sells": sells as u64, "wins": wins as u64, "losses": losses as u64,
            "win_rate": if sells > 0.0 { wins / sells } else { 0.0 },
            "total_fees": sim_core::fmt::round_n(s.pf_fees, 2),
            "cash_final": sim_core::fmt::round_n(s.cash_final, 2),
            "equity_final": sim_core::fmt::round_n(final_eq, 2),
            "equity_points": s.equity.len() as u64,
            "codes": store.codes().len() as u64,
            // 权益 mark 沿用往日收盘的 (标的×日) 次数（>0 = 持仓期内有标的当日无 bar，
            // 如停牌；权益按 mark-to-last 估值）。2026-10-01 新增，让该降级可见。
            "equity_carry_days": s.equity_carry_days as u64,
            // 权益横轴并入的越界成交日数（>0 = 有成交落在日线快照之外，原会静默漏账）
            "equity_days_extended": s.equity_days_extended as u64,
        },
        "corporate_actions": ca_json,
        "state": state_json,
        "trades": trades_json,
        "rejects": rejects_json,
        "equity": equity_json,
    }))
}

fn human_view(data: &serde_json::Value, top: usize) -> String {
    let g = |o: &serde_json::Value, k: &str| -> f64 {
        o.get(k).and_then(serde_json::Value::as_f64).unwrap_or(0.0)
    };
    let perf = data.get("perf").cloned().unwrap_or(json!({}));
    let stats = data.get("stats").cloned().unwrap_or(json!({}));
    let pct = |v: f64| format!("{:+.2}%", v * 100.0);
    let mut out = String::new();
    out.push_str("═══ 策略回测 · 绩效 ═══\n");
    out.push_str(&format!(
        "  总收益 {}   年化(244) {}   最大回撤 {}   夏普 {:.3}\n",
        pct(g(&perf, "total_return")),
        pct(g(&perf, "annualized")),
        pct(-g(&perf, "max_drawdown")),
        g(&perf, "sharpe"),
    ));
    out.push_str(&format!(
        "  期末权益 {}（起始 {}）  权益点 {}  收益观测 {}\n",
        group_fixed(g(&stats, "equity_final"), 2),
        group_fixed(g(&data["config"], "capital"), 2),
        stats.get("equity_points").unwrap_or(&json!(0)),
        perf.get("obs").unwrap_or(&json!(0)),
    ));
    out.push_str(&format!(
        "  决策 {} = 成交 {} + 拒单 {}   卖出 {}（胜 {} 负 {}，胜率 {:.1}%）  费用 {}\n",
        stats.get("decisions").unwrap_or(&json!(0)),
        stats.get("trades").unwrap_or(&json!(0)),
        stats.get("rejects").unwrap_or(&json!(0)),
        stats.get("sells").unwrap_or(&json!(0)),
        stats.get("wins").unwrap_or(&json!(0)),
        stats.get("losses").unwrap_or(&json!(0)),
        g(&stats, "win_rate") * 100.0,
        group_fixed(g(&stats, "total_fees"), 2),
    ));
    if let Some(st) = data.get("state").filter(|v| !v.is_null()) {
        out.push_str(&format!(
            "  试跑状态：trades {}  positions {}  equity {} 日 → {}\n",
            st["trades"],
            st["positions"],
            st["equity_days"],
            st["dir"].as_str().unwrap_or("")
        ));
    }
    // 除权除息会计层（有事件才打印；无事件 = 旧行为，不占版面）
    if let Some(ca) = data.get("corporate_actions")
        && ca
            .get("corporate_actions_applied")
            .and_then(serde_json::Value::as_u64)
            .unwrap_or(0)
            > 0
    {
        out.push_str(&format!(
            "  除权除息：事件 {} 次（分红 {}  送转 {} 股  配股 {} 次/{} 股/{} 元  放弃 {}）\n",
            ca["corporate_actions_applied"],
            group_fixed(g(ca, "dividends"), 2),
            group_fixed(g(ca, "send_shares"), 2),
            ca["pei_applied"],
            group_fixed(g(ca, "pei_shares"), 2),
            group_fixed(g(ca, "pei_cash"), 2),
            ca["pei_skipped"],
        ));
    }

    let trades = data
        .get("trades")
        .and_then(serde_json::Value::as_array)
        .cloned()
        .unwrap_or_default();
    out.push_str(&format!(
        "\n═══ 交易明细（前 {top} 笔 / 共 {}）═══\n",
        trades.len()
    ));
    out.push_str(&format!(
        "{:<12}{:<14}{:<6}{:>10}{:>14}{:>10}{:>12}{:>4}\n",
        "标的", "成交时刻", "方向", "数量", "价格", "费用", "盈亏", "延"
    ));
    for t in trades.iter().take(top) {
        let ts = |k: &str| {
            t.get(k)
                .and_then(serde_json::Value::as_str)
                .unwrap_or("")
                .to_string()
        };
        out.push_str(&format!(
            "{:<12}{:<14}{:<6}{:>10}{:>14}{:>10}{:>12}{:>4}\n",
            ts("ts_code"),
            ts("time"),
            if ts("side") == "buy" { "买" } else { "卖" },
            t.get("qty")
                .and_then(serde_json::Value::as_i64)
                .unwrap_or(0),
            group_fixed(
                t.get("price")
                    .and_then(serde_json::Value::as_f64)
                    .unwrap_or(0.0),
                4
            ),
            group_fixed(
                t.get("fee")
                    .and_then(serde_json::Value::as_f64)
                    .unwrap_or(0.0),
                2
            ),
            t.get("pnl")
                .and_then(serde_json::Value::as_f64)
                .map(|v| group_fixed(v, 2))
                .unwrap_or_else(|| "-".into()),
            t.get("defers")
                .and_then(serde_json::Value::as_i64)
                .unwrap_or(0),
        ));
    }

    let rejects = data
        .get("rejects")
        .and_then(serde_json::Value::as_array)
        .cloned()
        .unwrap_or_default();
    if !rejects.is_empty() {
        out.push_str(&format!("\n═══ 拒单（前 10 / 共 {}）═══\n", rejects.len()));
        for r in rejects.iter().take(10) {
            out.push_str(&format!(
                "  {} {} {}: {}\n",
                r.get("ts_code")
                    .and_then(serde_json::Value::as_str)
                    .unwrap_or(""),
                r.get("side")
                    .and_then(serde_json::Value::as_str)
                    .unwrap_or(""),
                r.get("decision_time")
                    .and_then(serde_json::Value::as_str)
                    .unwrap_or(""),
                r.get("reason")
                    .and_then(serde_json::Value::as_str)
                    .unwrap_or(""),
            ));
        }
    }
    out
}
