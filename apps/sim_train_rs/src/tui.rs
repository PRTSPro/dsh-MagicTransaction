//! tui —— 只追加控制台（对齐 console.py；滚动安全、零全屏重绘）。
//! CLI 语义对齐 cmd_tui：--json 拒绝（bad_args/1）；非 tty 或 --no-tui 降级为
//! 一次性状态输出（note 到 stderr + status_view + 尾空行）；tty 下进交互循环。
//! 界面层零业务逻辑（三条硬性约定一）：dispatch 只是 Session/Engine 语义的三端共用壳。
use std::io::Write;

use serde_json::Value;

use crate::engine::Engine;
use crate::render::{Palette, auto_width, color_enabled, group_fixed};
use crate::views;
use crate::{Fail, journal, market, session};

pub const HELP: &str = "命令：\n  n [k]      推进 k 根 K 线（默认 1）\n  b <股数>    买入（整手，100 股起）\n  ba <金额>   按金额买入（自动整手）\n  s <股数>    卖出（T+1：当日买入次日可卖）\n  f          结算并锁定本尝试\n  r          同行情重练（尝试 +1，解锁）\n  rep        尝试对比报表\n  st         重印状态面板\n  bars [k]   只看最近 k 根 K 线（表格，看精确数值）\n  k [k]      最近 k 根 K 线蜡烛图（默认 15 根）\n  cv <代码>  净值曲线对比（逗号分隔多只，如 cv 601138.SH,601398.SH [频率] [起日]）\n  ?          帮助\n  q          退出";

/// SimError 的 str(e) = 消息本体 —— 剥 Engine/journal 的错误前缀
fn clean_err(e: String) -> String {
    for p in [
        "rejected: ",
        "not_started: ",
        "not_found: ",
        "bad_args: ",
        "conflict: ",
        "finished: ",
        "error: ",
    ] {
        if let Some(m) = e.strip_prefix(p) {
            return m.to_string();
        }
    }
    e
}

fn need_missing(cmd: &str) -> String {
    format!("{cmd} 缺少参数")
}

fn parse_int(cmd: &str, v: &str) -> Result<i64, String> {
    v.parse::<i64>().map_err(|_| {
        format!("{cmd} 参数无效：'{v}'（invalid literal for int() with base 10: '{v}'）")
    })
}

fn parse_float(cmd: &str, v: &str) -> Result<f64, String> {
    v.parse::<f64>()
        .map_err(|_| format!("{cmd} 参数无效：'{v}'（could not convert string to float: '{v}'）"))
}

/// 带符号千分位定点（Python {:+,.2f}）
fn signed_money(v: f64) -> String {
    format!("{}{}", if v >= 0.0 { "+" } else { "" }, group_fixed(v, 2))
}

/// 执行一条控制台命令 → (提示, 附加视图|None)；Err = SimError str(e)
pub fn dispatch(
    eng: &mut Engine,
    mkt: &market::Market,
    line: &str,
    pal: &Palette,
) -> Result<(String, Option<String>), String> {
    let parts: Vec<&str> = line.split_whitespace().collect();
    if parts.is_empty() {
        return Err("空命令".to_string());
    }
    let cmd = parts[0].to_lowercase();
    let args = &parts[1..];
    match cmd.as_str() {
        "n" => {
            let k = match args.first() {
                Some(v) => parse_int("n", v)?,
                None => 1,
            };
            let bars = eng.next(k, mkt).map_err(clean_err)?;
            if bars.is_empty() {
                return Ok((
                    "已到区间末尾（无新 K 线），可 f 结算或 r 重练".to_string(),
                    None,
                ));
            }
            let clock = eng
                .state
                .get("clock")
                .and_then(Value::as_str)
                .unwrap_or("区间末尾");
            Ok((format!("推进 {} 根 → 时钟 {clock}", bars.len()), None))
        }
        "b" => {
            let Some(v0) = args.first() else {
                return Err(need_missing("b"));
            };
            let q = parse_int("b", v0)?;
            let tr = eng.buy(q, "", mkt).map_err(clean_err)?;
            Ok((tr_msg("买入", &tr, None), None))
        }
        "ba" => {
            let Some(v0) = args.first() else {
                return Err(need_missing("ba"));
            };
            let amt = parse_float("ba", v0)?;
            let tr = eng.buy_amount(amt, "", mkt).map_err(clean_err)?;
            Ok((tr_msg("买入", &tr, None), None))
        }
        "s" => {
            let Some(v0) = args.first() else {
                return Err(need_missing("s"));
            };
            let q = parse_int("s", v0)?;
            let tr = eng.sell(q, "", mkt).map_err(clean_err)?;
            let pnl = tr.get("pnl").and_then(Value::as_f64).unwrap_or(0.0);
            Ok((tr_msg("卖出", &tr, Some(pnl)), None))
        }
        "f" => {
            let r = eng.finish().map_err(clean_err)?;
            let msg = format!(
                "结算（第 {} 次）：收益 {}   买入持有 {}   超额 {}",
                r.get("attempt").and_then(Value::as_i64).unwrap_or(0),
                crate::render::fmt_pct(r.get("total_return").and_then(Value::as_f64), 2, true),
                crate::render::fmt_pct(r.get("buy_hold_return").and_then(Value::as_f64), 2, true),
                crate::render::fmt_pct(r.get("excess").and_then(Value::as_f64), 2, true),
            );
            let extra = views::result_view(&r, pal);
            Ok((msg, Some(extra)))
        }
        "r" => {
            let prev = eng.replay().map_err(clean_err)?;
            let attempt = eng
                .state
                .get("attempt")
                .and_then(Value::as_i64)
                .unwrap_or(0);
            let settled = prev.get("settled").and_then(Value::as_bool).unwrap_or(true);
            if settled {
                Ok((
                    format!(
                        "第 {} 次结算 {} → 已重置为第 {attempt} 次尝试",
                        prev.get("attempt").and_then(Value::as_i64).unwrap_or(0),
                        crate::render::fmt_pct(
                            prev.get("total_return").and_then(Value::as_f64),
                            2,
                            true
                        ),
                    ),
                    None,
                ))
            } else {
                Ok((
                    format!("本次尝试尚未推进，已直接重置为第 {attempt} 次尝试"),
                    None,
                ))
            }
        }
        "rep" => {
            let fv = session::open_file(&eng.name).map_err(clean_err)?;
            let rows = session::report_rows_of(&eng.name, &fv, mkt).map_err(clean_err)?;
            if rows.is_empty() {
                return Ok(("尚无记录：先 n 推进、f 结算".to_string(), None));
            }
            // P0：侧边栏档报表最多显示最近 10 次尝试
            let mut rows = rows;
            if crate::render::sidebar_compact() && rows.len() > 10 {
                let n = rows.len() - 10;
                rows.drain(..n);
            }
            // console.dispatch 的 rep 不传 code_name（head = 纯代码，对齐 Python 调用）
            let extra = views::report_view(&rows, Some(&eng.name), Some(&eng.config), pal, "");
            Ok(("尝试对比".to_string(), Some(extra)))
        }
        "st" => Ok(("状态".to_string(), None)),
        "bars" => {
            let k = match args.first() {
                Some(v) => parse_int("bars", v)?,
                None => {
                    if crate::render::sidebar_compact() {
                        10
                    } else {
                        20
                    }
                }
            } as usize;
            let bars = eng.recent_bars(k, mkt).map_err(clean_err)?;
            if bars.is_empty() {
                return Ok(("尚未开始（先 n 推进）".to_string(), None));
            }
            let flags_fn = |b: &Value| eng.flags_for(b, mkt);
            let extra = views::bars_view(&bars, Some(&flags_fn), pal, bars.len(), "K 线（已揭示）");
            Ok((format!("最近 {} 根", bars.len()), Some(extra)))
        }
        "k" | "candle" | "candles" => {
            let k = match args.first() {
                Some(v) => parse_int("k", v)?,
                None => {
                    if crate::render::sidebar_compact() {
                        8
                    } else {
                        15
                    }
                }
            } as usize;
            let bars = eng.recent_bars(k, mkt).map_err(clean_err)?;
            if bars.is_empty() {
                return Ok(("尚未开始（先 n 推进）".to_string(), None));
            }
            let code = eng.code().map_err(clean_err)?.to_string();
            let code_name = mkt.info(&code).0.unwrap_or_default();
            let title = format!("K 线蜡烛图 · {}", views::title_of(&eng.config, &code_name));
            let flags_fn = |b: &Value| eng.flags_for(b, mkt);
            let extra =
                views::candles_view(&bars, Some(&flags_fn), pal, bars.len(), &title, 14, 200);
            Ok((format!("最近 {} 根（蜡烛图）", bars.len()), Some(extra)))
        }
        "cv" | "curve" => cv_cmd(eng, mkt, args, pal),
        _ => Err(format!("未知命令：{cmd}（? 看帮助）")),
    }
}

fn tr_msg(verb: &str, tr: &Value, pnl: Option<f64>) -> String {
    let qty = group_fixed(tr.get("qty").and_then(Value::as_f64).unwrap_or(0.0), 0);
    let price = tr.get("price").and_then(Value::as_f64).unwrap_or(0.0);
    let fee = tr.get("fee").and_then(Value::as_f64).unwrap_or(0.0);
    let mut s = format!("{verb} {qty} 股 @ {}", group_fixed(price, 4));
    if let Some(p) = pnl {
        s.push_str(&format!("   本笔盈亏 {}", signed_money(p)));
    }
    s.push_str(&format!("   费用 {}", group_fixed(fee, 2)));
    s
}

/// cv/curve：会话外净值对比（对齐 console.dispatch 110-147，口径行短句版）
fn cv_cmd(
    eng: &mut Engine,
    mkt: &market::Market,
    args: &[&str],
    pal: &Palette,
) -> Result<(String, Option<String>), String> {
    let mut stacked = false;
    let mut style = String::from("braille");
    let mut pos: Vec<&str> = Vec::new();
    for x in args {
        if *x == "--stack" || *x == "--stacked" {
            stacked = true;
        } else if let Some(v) = x.strip_prefix("--style=") {
            style = v.to_string();
        } else if *x == "--line" || *x == "--quarter" || *x == "--braille" {
            style = x[2..].to_string();
        } else if !x.starts_with('-') {
            pos.push(*x);
        }
    }
    if !views::CURVE_STYLES.contains(&style.as_str()) {
        return Err(format!("风格可选：{}", views::CURVE_STYLES.join(" / ")));
    }
    if pos.is_empty() {
        return Err("cv 需要代码：cv 601138.SH,601398.SH [频率] [起日] [--stack]".to_string());
    }
    let freq = if pos.len() > 1 {
        pos[1].to_lowercase()
    } else {
        "day".to_string()
    };
    if !views::FREQ_CN.iter().any(|(k, _)| *k == freq) {
        let keys: Vec<&str> = views::FREQ_CN.iter().map(|(k, _)| *k).collect();
        return Err(format!("频率无效：{freq}（可选 {}）", keys.join("/")));
    }
    let start = pos.get(2).copied().unwrap_or("");
    let parsed = crate::curve::parse_codes(pos[0]);
    let (series, meta) =
        crate::curve::build_series(&parsed, &freq, start, "", 5, mkt).map_err(clean_err)?;
    let range = meta
        .get("range")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    let d0 = range
        .first()
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string();
    let d1 = range
        .get(1)
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string();
    // 人读路：points 对象 -> [time, nav]
    let read_series: Vec<Value> = series
        .iter()
        .map(|s| {
            let mut t = s.clone();
            if let Some(o) = t.as_object_mut()
                && let Some(pts) = o.get("points").and_then(Value::as_array)
            {
                let arr: Vec<Value> = pts
                    .iter()
                    .map(|p| {
                        let time = p.get("time").cloned().unwrap_or(Value::Null);
                        let nav = p.get("nav").cloned().unwrap_or(Value::Null);
                        serde_json::json!([time, nav])
                    })
                    .collect();
                o.insert("points".into(), Value::Array(arr));
            }
            t
        })
        .collect();
    let title = format!(
        "净值曲线对比 · {}   {d0} ~ {d1}   起点=1.000",
        views::freq_cn(&freq)
    );
    let mut text = views::curve_view(
        &read_series,
        pal,
        if crate::render::sidebar_compact() {
            10
        } else {
            16
        },
        auto_width(72, 12, 40, 200),
        &title,
        1.0,
        stacked,
        &style,
    );
    if read_series.len() > 1 {
        let headers = [
            "",
            "代码",
            "简称",
            "起价",
            "终价",
            "期间收益",
            "最大回撤",
            "净值高",
            "净值低",
        ];
        let aligns = [
            "left", "left", "left", "right", "right", "right", "right", "right", "right",
        ];
        let rows: Vec<Vec<String>> = read_series
            .iter()
            .map(|s| {
                let name = s.get("name").and_then(Value::as_str).unwrap_or("");
                vec![
                    s.get("mark")
                        .and_then(Value::as_str)
                        .unwrap_or("")
                        .to_string(),
                    s.get("code")
                        .and_then(Value::as_str)
                        .unwrap_or("")
                        .to_string(),
                    if name.is_empty() {
                        "-".to_string()
                    } else {
                        name.to_string()
                    },
                    group_fixed(
                        s.get("base_price").and_then(Value::as_f64).unwrap_or(0.0),
                        2,
                    ),
                    group_fixed(
                        s.get("last_price").and_then(Value::as_f64).unwrap_or(0.0),
                        2,
                    ),
                    crate::render::fmt_pct(s.get("total_return").and_then(Value::as_f64), 2, true),
                    crate::render::fmt_pct(s.get("max_drawdown").and_then(Value::as_f64), 2, false),
                    format!(
                        "{:.3}",
                        s.get("high").and_then(Value::as_f64).unwrap_or(0.0)
                    ),
                    format!("{:.3}", s.get("low").and_then(Value::as_f64).unwrap_or(0.0)),
                ]
            })
            .collect();
        text.push('\n');
        text.push_str(&crate::render::table(&headers, &rows, &aligns, None, None));
        text.push_str("\n  口径：起价/终价 = 后复权收盘价（元）；净值 = 终价 ÷ 起价（起点 1.000）");
        let lead = &read_series[0];
        let lead_ret = lead
            .get("total_return")
            .and_then(Value::as_f64)
            .unwrap_or(0.0);
        let lead_code = lead.get("code").and_then(Value::as_str).unwrap_or("");
        for s in read_series.iter().skip(1) {
            let other = s.get("code").and_then(Value::as_str).unwrap_or("");
            let r = s.get("total_return").and_then(Value::as_f64).unwrap_or(0.0);
            let diff = lead_ret - r;
            let (who, whom) = if diff >= 0.0 {
                (lead_code, other)
            } else {
                (other, lead_code)
            };
            text.push_str(&format!(
                "\n  相对强弱：{who} 领先 {whom} {}",
                crate::render::fmt_pct(Some(diff.abs()), 2, false)
            ));
        }
    }
    let _ = eng;
    Ok((
        format!("净值对比 {} 只（{d0} ~ {d1}）", read_series.len()),
        Some(text),
    ))
}

/// 完整面板块：状态 + 最近 K 线 + 成交（自洽可独立阅读；对齐 console.panel）
pub fn panel(eng: &Engine, mkt: &market::Market, pal: &Palette) -> String {
    let st = eng.status(mkt).unwrap_or_else(|_| serde_json::json!({}));
    let mut blocks = vec![views::status_view(&st, Some(&eng.config), pal)];
    let rb = eng.recent_bars(12, mkt).unwrap_or_default();
    if !rb.is_empty() {
        let flags_fn = |b: &Value| eng.flags_for(b, mkt);
        let title = format!("最近 {} 根 K 线", rb.len());
        blocks.push(views::candles_view(
            &rb,
            Some(&flags_fn),
            pal,
            rb.len(),
            &title,
            if crate::render::sidebar_compact() {
                6
            } else {
                9
            },
            200,
        ));
    } else if eng.state.get("clock").map(Value::is_null).unwrap_or(true) {
        blocks.push(pal.dim("  （尚未开始：输入 n 揭示第一根 K 线）"));
    }
    let trades = session::open_file(&eng.name)
        .ok()
        .and_then(|f| session::trades_of(&f).ok())
        .unwrap_or_default();
    if !trades.is_empty() {
        blocks.push(views::trades_view(&trades, pal, "成交"));
    }
    blocks.join("\n")
}

/// 交互控制台主循环（只追加输出；q / Ctrl-D / Ctrl-C 退出）
pub fn run_console(eng: &mut Engine, mkt: &market::Market, pal: &Palette, clear_between: bool) {
    println!(
        "{}",
        pal.bold(&format!("=== sim_train 控制台 · {} ===", eng.name))
    );
    println!(
        "{}",
        pal.dim("只追加输出，不重绘 —— 上下滚动看到的是完整历史。")
    );
    println!("{HELP}");
    println!();
    println!("{}", panel(eng, mkt, pal));
    loop {
        print!("{}> ", eng.name);
        let _ = std::io::stdout().flush();
        let mut line = String::new();
        match std::io::stdin().read_line(&mut line) {
            Ok(0) | Err(_) => {
                println!();
                break;
            }
            Ok(_) => {}
        }
        let line = line.trim();
        if line.is_empty() {
            // 空行 = st
        }
        let effective = if line.is_empty() { "st" } else { line };
        let first = effective
            .split_whitespace()
            .next()
            .unwrap_or("")
            .to_lowercase();
        if matches!(first.as_str(), "q" | "quit" | "exit") {
            break;
        }
        if matches!(first.as_str(), "?" | "help") {
            println!("{HELP}");
            continue;
        }
        if clear_between && std::io::IsTerminal::is_terminal(&std::io::stdout()) {
            print!("\x1b[2J\x1b[H");
            let _ = std::io::stdout().flush();
        }
        let name = eng.name.clone();
        match dispatch(eng, mkt, effective, pal) {
            Ok((msg, extra)) => {
                let _ = journal::record(&name, effective, true, &msg, None, "console");
                println!();
                println!("{}", pal.bold(&format!("── {msg}")));
                if let Some(x) = extra {
                    println!("{x}");
                }
                // 对齐 console.py:187 —— cv/curve 是会话外视图，不叠会话面板
                let no_panel = matches!(first.as_str(), "cv" | "curve");
                if !no_panel {
                    println!("{}", panel(eng, mkt, pal));
                }
            }
            Err(e) => {
                let _ = journal::record(&name, effective, false, &e, None, "console");
                println!("{}", pal.red(&format!("✗ {e}")));
            }
        }
    }
    println!(
        "{}",
        pal.dim(&format!(
            "（已退出控制台；会话 {} 已落盘，可用 CLI/--json 继续）",
            eng.name
        ))
    );
}

/// CLI 入口（对齐 cmd_tui）
pub fn cmd(rest: &[String]) -> Result<(), Fail> {
    let mut no_tui = false;
    let mut full = false;
    let mut clear = false;
    let mut name: Option<String> = None;
    let mut i = 0;
    while i < rest.len() {
        let mut missing = false;
        match rest[i].as_str() {
            "--json" => {
                return Err(Fail {
                    code: "bad_args",
                    msg: "tui 是人读界面，不支持 --json；机器接口请用具体子命令".into(),
                    exit: 1,
                });
            }
            "--no-color" => {}
            "--if-rev" => {
                i += 1;
            }
            "--no-tui" => no_tui = true,
            "--full" => full = true,
            "--clear" => clear = true,
            "--name" => match rest.get(i + 1) {
                Some(v) => {
                    name = Some(v.clone());
                    i += 1;
                }
                None => missing = true,
            },
            s if s.starts_with("--") => return Err(crate::usage(format!("未知参数：{s}"))),
            s => return Err(crate::usage(format!("tui 不接受位置参数：{s}"))),
        }
        if missing {
            return Err(crate::usage("--name 缺少值"));
        }
        i += 1;
    }
    let target = crate::pick_target(name.as_deref())?;
    let file = crate::open_or_fail("tui", &target)?;
    let mkt = market::Market::open().map_err(crate::internal)?;
    let mut eng = Engine::load(&target, None).map_err(Fail::from)?;
    let _ = file;
    let tty = std::io::IsTerminal::is_terminal(&std::io::stdout());
    let pal = Palette::new(color_enabled(false));
    if no_tui || !tty {
        // 降级：一次性状态输出（note 到 stderr；stdout = status_view + 尾空行）
        eprintln!("（非 tty 或 --no-tui：TUI 降级为一次性状态输出；交互面板请在真实终端运行）");
        let st = eng.status(&mkt).map_err(Fail::from)?;
        println!("{}", views::status_view(&st, Some(&eng.config), &pal));
        println!(); // out.emit(..., "") 的尾空行
        return Ok(());
    }
    if full {
        eprintln!("（--full 全屏版未迁移 Rust：以只追加控制台运行 —— 本机终端全屏必现半截帧）");
    }
    run_console(&mut eng, &mkt, &pal, clear);
    println!(); // 收尾 emit(..., "") 的尾空行
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn copy_dir(src: &std::path::Path, dst: &std::path::Path) {
        std::fs::create_dir_all(dst).expect("mkdir");
        for e in std::fs::read_dir(src).expect("read seed") {
            let e = e.expect("entry");
            let to = dst.join(e.file_name());
            if e.file_type().expect("ft").is_dir() {
                copy_dir(&e.path(), &to);
            } else {
                std::fs::copy(e.path(), &to).expect("copy");
            }
        }
    }

    fn norm_str(s: &str) -> String {
        let s: String = s.chars().filter(|c| (*c as u32) != 13).collect();
        let b = s.as_bytes();
        let mut out = String::with_capacity(s.len());
        let mut i = 0;
        while i < b.len() {
            if i + 19 <= b.len()
                && (0..4).all(|k| b[i + k].is_ascii_digit())
                && b[i + 4] == b'-'
                && b[i + 7] == b'-'
                && b[i + 10] == b'T'
                && b[i + 13] == b':'
                && b[i + 16] == b':'
            {
                out.push_str("<TS>");
                i += 19;
                continue;
            }
            let n = s[i..].chars().next().unwrap().len_utf8();
            out.push_str(&s[i..i + n]);
            i += n;
        }
        out
    }

    fn norm_val(v: &mut Value) {
        match v {
            Value::String(s) => *s = norm_str(s),
            Value::Array(a) => a.iter_mut().for_each(norm_val),
            Value::Object(m) => m.values_mut().for_each(norm_val),
            _ => {}
        }
    }

    /// 14 命令序列跨语言重放：与 Python console.dispatch golden 逐条比对
    #[test]
    fn dispatch_replays_python_golden() {
        let base = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures");
        let work = base.join("work").join("tui_unit");
        let _ = std::fs::remove_dir_all(&work);
        copy_dir(&base.join("seed"), &work);
        unsafe { std::env::set_var("SIM_TRAIN_DATA", &work) };
        let golden_txt =
            std::fs::read_to_string(base.join("expect").join("tui_dispatch.json")).expect("golden");
        let golden: Vec<Value> = serde_json::from_str(&golden_txt).expect("golden json");
        let mkt = market::Market::open().expect("market");
        let mut eng = Engine::load("seed_eng", None).expect("load");
        let pal = Palette::new(false);
        for g in &golden {
            let line = g["cmd"].as_str().expect("cmd");
            let got = dispatch(&mut eng, &mkt, line, &pal);
            let rec = match got {
                Ok((msg, extra)) => {
                    let mut r = json!({"cmd": line, "ok": true, "msg": msg, "extra": extra});
                    norm_val(&mut r);
                    r
                }
                Err(e) => {
                    let mut r = json!({"cmd": line, "ok": false, "msg": e, "extra": Value::Null});
                    norm_val(&mut r);
                    r
                }
            };
            let mut exp = g.clone();
            norm_val(&mut exp);
            assert_eq!(
                rec.to_string(),
                exp.to_string(),
                "[{}] dispatch diff | got: {} | exp: {}",
                line,
                rec,
                exp
            );
        }
    }
}
