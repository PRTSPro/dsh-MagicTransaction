//! sim_train 迁 Rust —— 批次 1 只读五命令 + 批次 2 首批写命令 rm/new。
//! 分发照抄 md_tools build-biz 的手写 while 模式（零新依赖，不引 clap）。
//!
//! 退出码与记账对齐 cli.main + _journal_cli：
//!   - argparse 等价用法错 -> 2（SystemExit(2) 在 try 外 -> **不记账**）
//!   - SimError 全体 / not_found -> 1（记账 ok=false，summary = 错误消息）
//!   - 兜底内部错误 -> 3 code "internal"（记账 summary = "内部错误"，Python 侧
//!     带异常类型名 —— 跨语言类型名不同，fixture 不覆盖该路径）
//!   - 成功 -> 记账 ok=true，summary = _summarize(last.data)，rev = data.status.rev
//!   - _SKIP_JOURNAL = journal/serve/tui/ind/watch/status/list/report 不记账；
//!     curve 是记账的（Python 侧不在 SKIP —— 2026-09-23 实测踩过 fixture 污染）。
//!
//! 批次 1 只读命令的 --if-rev 接受但不校验（check_rev 仅写命令用，随命令迁移）。
#![allow(linker_messages)] // MSVC link.exe stdout noise
mod curve;
mod emit;
mod engine;
mod journal;
mod locking;
mod market;
mod rules;
mod session;
mod timefmt;

use std::process::ExitCode;

use serde_json::{Value, json};

/// 命令失败载体（code 对齐 envelope.error.code，exit 对齐 cli.main 分支）
struct Fail {
    code: &'static str,
    msg: String,
    exit: u8,
}

/// argparse 等价用法错 -> 2（Python 侧 SystemExit 不进 try -> 不记账）
fn usage(msg: impl Into<String>) -> Fail {
    Fail {
        code: "bad_args",
        msg: msg.into(),
        exit: 2,
    }
}

/// SimError 全体 -> 1（bad_args 业务分支 / no_session / conflict / not_found / error）
fn biz(code: &'static str, msg: impl Into<String>) -> Fail {
    Fail {
        code,
        msg: msg.into(),
        exit: 1,
    }
}

/// 兜底内部错误 -> 3（code = "internal"）
fn internal(msg: impl Into<String>) -> Fail {
    Fail {
        code: "internal",
        msg: msg.into(),
        exit: 3,
    }
}

/// session/journal 写侧的 String 错误按前缀分流到对应 code（统一错误分派入口）：
/// bad_args/not_found/conflict/error 前缀 -> SimError 族(1)；LockTimeout 保留类型名
/// 前缀 -> internal(3)（对齐 Python 兜底 fail 的 f"{type}: {e}"）；"internal: " 去前缀。
impl From<String> for Fail {
    fn from(msg: String) -> Fail {
        if let Some(m) = msg.strip_prefix("bad_args: ") {
            biz("bad_args", m)
        } else if let Some(m) = msg.strip_prefix("not_found: ") {
            biz("not_found", m)
        } else if msg.starts_with("OSError: NotFound") {
            biz("not_found", msg)
        } else if let Some(m) = msg.strip_prefix("conflict: ") {
            biz("conflict", m)
        } else if let Some(m) = msg.strip_prefix("error: ") {
            biz("error", m)
        } else if let Some(m) = msg.strip_prefix("finished: ") {
            biz("finished", m)
        } else if let Some(m) = msg.strip_prefix("not_started: ") {
            biz("not_started", m)
        } else if let Some(m) = msg.strip_prefix("rejected: ") {
            biz("rejected", m)
        } else if msg.starts_with("ValueError: ") || msg.starts_with("TypeError: ") {
            // Python 兜底：fail(cmd, "internal", f"{type}: {e}") —— 保留类型名前缀、exit 3
            internal(msg)
        } else if let Some(m) = msg.strip_prefix("internal: ") {
            internal(m)
        } else {
            internal(msg)
        }
    }
}

type CmdResult = Result<(), Fail>;

fn main() -> ExitCode {
    let argv: Vec<String> = std::env::args().skip(1).collect();
    if argv.is_empty() {
        let as_json = false;
        print_fail(
            "",
            &Fail {
                code: "bad_args",
                msg: "缺少命令".into(),
                exit: 2,
            },
            as_json,
        );
        return ExitCode::from(2);
    }
    let cmd = argv[0].clone();
    let rest = &argv[1..];
    // 对齐 argparse：顶层或子命令处的 --json 都算（失败出口按此分流 stdout/stderr）
    let as_json = rest.iter().any(|a| a == "--json");

    let res: CmdResult = match cmd.as_str() {
        "list" => cmd_list(rest),
        "journal" => cmd_journal(rest),
        "status" => cmd_status(rest),
        "report" => cmd_report(rest),
        "curve" => cmd_curve(rest),
        "next" => cmd_next(rest),
        "buy" => cmd_buy(rest),
        "sell" => cmd_sell(rest),
        "finish" => cmd_finish(rest),
        "replay" => cmd_replay(rest),
        "rm" => cmd_rm(rest),
        "new" => cmd_new(rest),
        other => Err(usage(format!(
            "未知命令：{other}（迁移中，已实现：list journal status report curve rm new）"
        ))),
    };

    // 输出失败出口（对齐：fail 先打印，记账在后）
    let exit = match &res {
        Ok(()) => 0u8,
        Err(f) => {
            print_fail(&cmd, f, as_json);
            f.exit
        }
    };
    record_cli(&cmd, &res, exit);
    ExitCode::from(exit)
}

fn print_fail(cmd: &str, f: &Fail, as_json: bool) {
    if as_json {
        println!("{}", emit::fail(cmd, f.code, &f.msg));
    } else {
        eprintln!("{}", f.msg);
    }
}

/// 对齐 _journal_cli：cmd 不在 SKIP 且非 argparse 失败(exit 2) 才记；
/// LAST 缺失（人读占位分支未走 emit）时跳过 —— 人读视图迁移时随 views 一并收口。
fn record_cli(cmd: &str, res: &CmdResult, _exit: u8) {
    const SKIP: &[&str] = &[
        "journal", "serve", "tui", "ind", "watch", "status", "list", "report",
    ];
    if SKIP.contains(&cmd) {
        return;
    }
    if let Err(f) = res
        && f.exit == 2
    {
        return;
    }
    let cmdline = journal::cmdline_of(cmd);
    let name = journal::record_session_name();
    match res {
        Ok(()) => {
            let Some((command, data)) = emit::take_last() else {
                return; // 人读占位分支：未走 emit，无数据可记（见文件头）
            };
            let summary = journal::summarize_of(&command, &data);
            let rev = data
                .get("status")
                .and_then(|s| s.get("rev"))
                .and_then(Value::as_i64);
            let _ = journal::record(&name, &cmdline, true, &summary, rev);
        }
        Err(f) => {
            let _ = emit::take_last();
            if f.exit == 3 {
                // Python: summary = f"内部错误 {type(e).__name__}"（类型名跨语言不同）
                let _ = journal::record(&name, &cmdline, false, "内部错误", None);
            } else {
                let _ = journal::record(&name, &cmdline, false, &f.msg, None);
            }
        }
    }
}

fn human_hint(cmd: &str) -> CmdResult {
    println!("{cmd} 人读视图迁移中（Python 版为正主）；机器接口：sim_train {cmd} --json");
    Ok(())
}

/// 读会话文件的统一错误分派：NotFound -> not_found(1)；其余 -> internal(3)
fn open_or_fail(cmd: &str, name: &str) -> Result<Value, Fail> {
    match session::open_file(name) {
        Ok(f) => Ok(f),
        Err(e) => {
            if e.starts_with("OSError: NotFound") {
                Err(biz("not_found", format!("{cmd}: {e}")))
            } else {
                Err(internal(e))
            }
        }
    }
}

/// pick：name 缺省取当前会话；皆无 -> no_session（对齐 cli.py pick + NoSessionError）
fn pick_target(name: Option<&str>) -> Result<String, Fail> {
    let target = name
        .filter(|s| !s.is_empty())
        .map(str::to_string)
        .or_else(session::current_name);
    target.ok_or_else(|| biz("no_session", "没有当前会话：先 new，或用 --name 指定"))
}

/// sim_train list [--json]
fn cmd_list(rest: &[String]) -> CmdResult {
    let mut as_json = false;
    for a in rest {
        match a.as_str() {
            "--json" => as_json = true,
            "--no-color" | "--if-rev" => {}
            s if s.starts_with("--") => return Err(usage(format!("未知参数：{s}"))),
            s => return Err(usage(format!("list 不接受位置参数：{s}"))),
        }
    }
    if !as_json {
        return human_hint("list");
    }
    let cur = session::current_name();
    let mkt = market::Market::open().map_err(internal)?;
    let names = session::list_names();
    let items: Vec<_> = names
        .iter()
        .map(|n| session::list_item(n, cur.as_deref(), &mkt))
        .collect();
    let data = json!({"sessions": items, "current": cur});
    println!("{}", emit::ok("list", &data));
    Ok(())
}

/// sim_train journal [--json] [--since S] [--limit N] [--session S]
///                     [--since-seq N] [--actor A] [--source SRC]
fn cmd_journal(rest: &[String]) -> CmdResult {
    let mut as_json = false;
    let mut since: Option<String> = None;
    let mut limit: i64 = 50;
    let mut sess: Option<String> = None;
    let mut since_seq: Option<i64> = None;
    let mut actor: Option<String> = None;
    let mut source: Option<String> = None;
    let mut i = 0;
    while i < rest.len() {
        let a = rest[i].clone();
        let take = |i: &mut usize| -> Option<String> {
            *i += 1;
            rest.get(*i).cloned()
        };
        let mut missing = false;
        match a.as_str() {
            "--json" => as_json = true,
            "--no-color" => {}
            "--if-rev" => {
                i += 1;
            }
            "--since" => match take(&mut i) {
                Some(v) => since = Some(v),
                None => missing = true,
            },
            "--session" => match take(&mut i) {
                Some(v) => sess = Some(v),
                None => missing = true,
            },
            "--actor" => match take(&mut i) {
                Some(v) => actor = Some(v),
                None => missing = true,
            },
            "--source" => match take(&mut i) {
                Some(v) => source = Some(v),
                None => missing = true,
            },
            "--limit" => match take(&mut i) {
                Some(v) => match v.parse::<i64>() {
                    Ok(n) => limit = n,
                    Err(_) => return Err(usage(format!("--limit 须为整数：{v}"))),
                },
                None => missing = true,
            },
            "--since-seq" => match take(&mut i) {
                Some(v) => match v.parse::<i64>() {
                    Ok(n) => since_seq = Some(n),
                    // Python type=str -> read() 内 int() ValueError -> 兜底 exit 3
                    Err(_) => return Err(internal(format!("ValueError: since-seq 须为整数：{v}"))),
                },
                None => missing = true,
            },
            s if s.starts_with("--") => return Err(usage(format!("未知参数：{s}"))),
            s => return Err(usage(format!("journal 不接受位置参数：{s}"))),
        }
        if missing {
            return Err(usage(format!("{a} 缺少值")));
        }
        i += 1;
    }
    if !as_json {
        return human_hint("journal");
    }
    let since = since.filter(|s| !s.is_empty());
    let sess = sess.filter(|s| !s.is_empty());
    let actor = actor.filter(|s| !s.is_empty());
    let source = source.filter(|s| !s.is_empty());
    let entries = journal::read(
        since.as_deref(),
        limit,
        sess.as_deref(),
        since_seq,
        actor.as_deref(),
        source.as_deref(),
    )
    .map_err(internal)?;
    let count = entries.len();
    let data = json!({"entries": entries, "path": journal::path_str(), "count": count});
    println!("{}", emit::ok("journal", &data));
    Ok(())
}

/// sim_train status [--json] [--name N]
fn cmd_status(rest: &[String]) -> CmdResult {
    let mut as_json = false;
    let mut name: Option<String> = None;
    let mut i = 0;
    while i < rest.len() {
        let mut missing = false;
        match rest[i].as_str() {
            "--json" => as_json = true,
            "--no-color" => {}
            "--if-rev" => {
                i += 1;
            }
            "--name" => match rest.get(i + 1) {
                Some(v) => {
                    name = Some(v.clone());
                    i += 1;
                }
                None => missing = true,
            },
            s if s.starts_with("--") => return Err(usage(format!("未知参数：{s}"))),
            s => return Err(usage(format!("status 不接受位置参数：{s}"))),
        }
        if missing {
            return Err(usage("--name 缺少值"));
        }
        i += 1;
    }
    if !as_json {
        return human_hint("status");
    }
    let target = pick_target(name.as_deref())?;
    let file = open_or_fail("status", &target)?;
    let mkt = market::Market::open().map_err(internal)?;
    let st = session::status_of(&target, &file, &mkt).map_err(internal)?;
    let config = session::config_of(&file).unwrap_or(Value::Null);
    let trades = session::trades_of(&file).unwrap_or_default();
    let data = json!({"status": st, "config": config, "trades": trades});
    println!("{}", emit::ok("status", &data));
    Ok(())
}

/// sim_train report [--json] [--name N] [--out PATH]
fn cmd_report(rest: &[String]) -> CmdResult {
    let mut as_json = false;
    let mut name: Option<String> = None;
    let mut i = 0;
    while i < rest.len() {
        let mut missing = false;
        match rest[i].as_str() {
            "--json" => as_json = true,
            "--no-color" => {}
            "--if-rev" => {
                i += 1;
            }
            "--name" => match rest.get(i + 1) {
                Some(v) => {
                    name = Some(v.clone());
                    i += 1;
                }
                None => missing = true,
            },
            "--out" => {
                return Err(usage("--out 导出（.csv/.md）迁移中，暂请使用 Python 版"));
            }
            s if s.starts_with("--") => return Err(usage(format!("未知参数：{s}"))),
            s => return Err(usage(format!("report 不接受位置参数：{s}"))),
        }
        if missing {
            return Err(usage("--name 缺少值"));
        }
        i += 1;
    }
    if !as_json {
        return human_hint("report");
    }
    let target = pick_target(name.as_deref())?;
    let file = open_or_fail("report", &target)?;
    let mkt = market::Market::open().map_err(internal)?;
    let rows = session::report_rows_of(&target, &file, &mkt).map_err(internal)?;
    // 对齐 cmd_report：空行集无 exported 键，非空才有（值 null）
    let data = if rows.is_empty() {
        json!({"session": target, "rows": rows})
    } else {
        json!({"session": target, "rows": rows, "exported": Value::Null})
    };
    println!("{}", emit::ok("report", &data));
    Ok(())
}

/// sim_train curve -c CODES [-f FREQ] [-s START] [-e END]
///                  [--height N] [--width N] [--stacked] [--style S] [--smooth N]
fn cmd_curve(rest: &[String]) -> CmdResult {
    let mut as_json = false;
    let mut codes: Option<String> = None;
    let mut freq = String::from("day");
    let mut start = String::new();
    let mut end = String::new();
    let mut smooth: i64 = 5;
    let mut i = 0;
    while i < rest.len() {
        let mut missing = false;
        let a = rest[i].clone();
        let take = |i: &mut usize| -> Option<String> {
            *i += 1;
            rest.get(*i).cloned()
        };
        match a.as_str() {
            "--json" => as_json = true,
            "--no-color" => {}
            "--if-rev" => {
                i += 1;
            }
            "--stacked" => {}
            "-c" | "--codes" => match take(&mut i) {
                Some(v) => codes = Some(v),
                None => missing = true,
            },
            "-f" | "--freq" => match take(&mut i) {
                Some(v) => {
                    if market::Market::freq_src(&v).is_err() {
                        return Err(usage(format!("频率无效：{v}")));
                    }
                    freq = v;
                }
                None => missing = true,
            },
            "-s" | "--start" => match take(&mut i) {
                Some(v) => start = v,
                None => missing = true,
            },
            "-e" | "--end" => match take(&mut i) {
                Some(v) => end = v,
                None => missing = true,
            },
            "--smooth" => match take(&mut i) {
                Some(v) => match v.parse::<i64>() {
                    Ok(n) => smooth = n,
                    Err(_) => return Err(usage(format!("--smooth 须为整数：{v}"))),
                },
                None => missing = true,
            },
            "--height" | "--width" => match take(&mut i) {
                Some(v) => {
                    if v.parse::<i64>().is_err() {
                        return Err(usage(format!("{a} 须为整数：{v}")));
                    }
                }
                None => missing = true,
            },
            "--style" => match take(&mut i) {
                Some(v) => {
                    if !["braille", "line", "quarter"].contains(&v.as_str()) {
                        return Err(usage(format!("--style 无效：{v}（braille/line/quarter）")));
                    }
                }
                None => missing = true,
            },
            s if s.starts_with("--") || s.starts_with('-') => {
                return Err(usage(format!("未知参数：{s}")));
            }
            s => return Err(usage(format!("curve 不接受位置参数：{s}"))),
        }
        if missing {
            return Err(usage(format!("{a} 缺少值")));
        }
        i += 1;
    }
    if !as_json {
        return human_hint("curve");
    }
    let Some(codes_raw) = codes else {
        return Err(usage("the following arguments are required: -c/--codes"));
    };
    // curve 是记账命令（不在 _SKIP_JOURNAL）；_cmdline keys 无 codes -> 只填 freq/start/end
    journal::set_fields(journal::Fields {
        freq: freq.clone(),
        start: start.clone(),
        end: end.clone(),
        ..Default::default()
    });
    let parsed = curve::parse_codes(&codes_raw);
    let mkt = market::Market::open().map_err(internal)?;
    let (series, meta) =
        curve::build_series(&parsed, &freq, &start, &end, smooth, &mkt).map_err(|msg| {
            if let Some(m) = msg.strip_prefix("bad_args: ") {
                biz("bad_args", m)
            } else if let Some(m) = msg.strip_prefix("error: ") {
                biz("error", m)
            } else {
                internal(msg)
            }
        })?;
    let mut data = meta;
    data["series"] = Value::Array(series);
    println!("{}", emit::ok("curve", &data));
    Ok(())
}

/// sim_train rm [name] [-y/--yes] [--json]
fn cmd_rm(rest: &[String]) -> CmdResult {
    let mut as_json = false;
    let mut yes = false;
    let mut name: Option<String> = None;
    for a in rest {
        match a.as_str() {
            "--json" => as_json = true,
            "--no-color" | "--if-rev" => {}
            "-y" | "--yes" => yes = true,
            s if s.starts_with("--") => return Err(usage(format!("未知参数：{s}"))),
            s if s.starts_with('-') => return Err(usage(format!("未知参数：{s}"))),
            s => {
                if name.is_some() {
                    return Err(usage(format!("rm 不接受多个位置参数：{s}")));
                }
                name = Some(s.to_string());
            }
        }
    }
    if !as_json {
        return human_hint("rm");
    }
    let target = name
        .clone()
        .filter(|s| !s.is_empty())
        .or_else(session::current_name);
    let Some(target) = target else {
        return Err(biz("bad_args", "需指定会话名：rm <name>（或用 list 查看）"));
    };
    journal::set_fields(journal::Fields {
        name: name.clone().unwrap_or_default(),
        ..Default::default()
    });
    if !yes {
        // Python 在 tty 下交互确认；非 tty -> BadArgsError（1）。Rust 不实现交互：无 -y 一律拒
        return Err(biz("bad_args", "非交互环境请加 -y/--yes 确认"));
    }
    let removed = session::delete_session(&target)?;
    let data = json!({"name": target, "removed": removed});
    println!("{}", emit::ok("rm", &data));
    Ok(())
}

/// sim_train new -c CODE -f FREQ -s START -e END [-k CAPITAL] [--name N] ...
fn cmd_new(rest: &[String]) -> CmdResult {
    let mut as_json = false;
    let mut code: Option<String> = None;
    let mut freq = String::from("day");
    let mut start: Option<String> = None;
    let mut end: Option<String> = None;
    let mut capital: f64 = 1_000_000.0;
    let mut commission = session::defaults::COMMISSION_RATE;
    let mut slippage = session::defaults::SLIPPAGE_BP;
    let mut ignore_suspension = false;
    let mut ignore_limit = false;
    let mut limit_tol = session::defaults::LIMIT_TOL;
    let mut name: Option<String> = None;
    let mut note = String::new();
    let mut i = 0;
    while i < rest.len() {
        let mut missing = false;
        let a = rest[i].clone();
        let take = |i: &mut usize| -> Option<String> {
            *i += 1;
            rest.get(*i).cloned()
        };
        match a.as_str() {
            "--json" => as_json = true,
            "--no-color" | "--if-rev" => {
                i += 1;
            }
            "-c" | "--code" => match take(&mut i) {
                Some(v) => code = Some(v),
                None => missing = true,
            },
            "-f" | "--freq" => match take(&mut i) {
                Some(v) => {
                    if market::Market::freq_src(&v).is_err() {
                        return Err(usage(format!("频率无效：{v}")));
                    }
                    freq = v;
                }
                None => missing = true,
            },
            "-s" | "--start" => match take(&mut i) {
                Some(v) => start = Some(v),
                None => missing = true,
            },
            "-e" | "--end" => match take(&mut i) {
                Some(v) => end = Some(v),
                None => missing = true,
            },
            "-k" | "--capital" => match take(&mut i) {
                Some(v) => match v.parse::<f64>() {
                    Ok(x) => capital = x,
                    Err(_) => return Err(usage(format!("--capital 须为数值：{v}"))),
                },
                None => missing = true,
            },
            "--commission" => match take(&mut i) {
                Some(v) => match v.parse::<f64>() {
                    Ok(x) => commission = x,
                    Err(_) => return Err(usage(format!("--commission 须为数值：{v}"))),
                },
                None => missing = true,
            },
            "--slippage" => match take(&mut i) {
                Some(v) => match v.parse::<f64>() {
                    Ok(x) => slippage = x,
                    Err(_) => return Err(usage(format!("--slippage 须为数值：{v}"))),
                },
                None => missing = true,
            },
            "--limit-tol" => match take(&mut i) {
                Some(v) => match v.parse::<f64>() {
                    Ok(x) => limit_tol = x,
                    Err(_) => return Err(usage(format!("--limit-tol 须为数值：{v}"))),
                },
                None => missing = true,
            },
            "--ignore-suspension" => ignore_suspension = true,
            "--ignore-price-limit" => ignore_limit = true,
            "--name" => match take(&mut i) {
                Some(v) => name = Some(v),
                None => missing = true,
            },
            "--note" => match take(&mut i) {
                Some(v) => note = v,
                None => missing = true,
            },
            s if s.starts_with("--") || s.starts_with('-') => {
                return Err(usage(format!("未知参数：{s}")));
            }
            s => return Err(usage(format!("new 不接受位置参数：{s}"))),
        }
        if missing {
            return Err(usage(format!("{a} 缺少值")));
        }
        i += 1;
    }
    if !as_json {
        return human_hint("new");
    }
    let (Some(code), Some(start_raw), Some(end_raw)) = (code, start, end) else {
        return Err(usage(
            "the following arguments are required: -c/--code, -s/--start, -e/--end",
        ));
    };
    // _cmdline 记 argparse 原始值（start/end 未归一）
    journal::set_fields(journal::Fields {
        name: name.clone().unwrap_or_default(),
        code: code.clone(),
        freq: freq.clone(),
        start: start_raw.clone(),
        end: end_raw.clone(),
        ..Default::default()
    });
    let cfg = session::new_config(
        &code,
        &freq,
        &session::norm_date(&start_raw),
        &session::norm_date(&end_raw),
        capital,
        commission,
        slippage,
        !ignore_suspension,
        !ignore_limit,
        limit_tol,
        &note,
    )?;
    let sname = name
        .clone()
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| format!("{}_{}_{}_{}", code, freq, cfg.start, cfg.end));
    session::create_session(&sname, &cfg)?;
    session::set_current(&sname)?;
    let mkt = market::Market::open().map_err(internal)?;
    let file = session::open_file(&sname).map_err(internal)?;
    let st = session::status_of(&sname, &file, &mkt).map_err(internal)?;
    // 首根 1 手资金预警（对齐 cmd_new 121-129）
    let mut warnings: Vec<String> = Vec::new();
    let first = mkt
        .bars(&code, &freq, &cfg.end, &cfg.start)
        .map_err(internal)?
        .into_iter()
        .find(|(_, c)| c.is_some() && c.unwrap_or(0.0) != 0.0);
    if let Some((_, Some(close))) = first {
        let lot = cfg.fees.lot;
        let need = close * (1.0 + cfg.fees.slippage_bp / 10000.0) * lot as f64;
        if cfg.capital < need {
            warnings.push(format!(
                "资金 {:.0} 不足 1 手（首根收盘约 {:.2}，1 手约需 {:.0}）：买入会失败，建议提高 -k",
                cfg.capital, close, need
            ));
        }
    }
    let config = cfg.to_value();
    let data = json!({
        "session": sname,
        "config": config,
        "status": st,
        "warnings": warnings,
    });
    println!("{}", emit::ok("new", &data));
    Ok(())
}

/// sim_train next [-n K] [--name N] [--if-rev R] [--json]
fn cmd_next(rest: &[String]) -> CmdResult {
    let mut as_json = false;
    let mut name: Option<String> = None;
    let mut expect_rev: Option<String> = None;
    let mut n: i64 = 1;
    let mut i = 0;
    while i < rest.len() {
        let mut missing = false;
        let a = rest[i].clone();
        let take = |i: &mut usize| -> Option<String> {
            *i += 1;
            rest.get(*i).cloned()
        };
        match a.as_str() {
            "--json" => as_json = true,
            "--no-color" => {}
            "--if-rev" => match take(&mut i) {
                Some(v) => expect_rev = Some(v),
                None => missing = true,
            },
            "--name" => match take(&mut i) {
                Some(v) => name = Some(v),
                None => missing = true,
            },
            "-n" => match take(&mut i) {
                Some(v) => match v.parse::<i64>() {
                    Ok(k) => n = k,
                    Err(_) => return Err(usage(format!("-n 须为整数：{v}"))),
                },
                None => missing = true,
            },
            s if s.starts_with("--") || s.starts_with('-') => {
                return Err(usage(format!("未知参数：{s}")));
            }
            s => return Err(usage(format!("next 不接受位置参数：{s}"))),
        }
        if missing {
            return Err(usage(format!("{a} 缺少值")));
        }
        i += 1;
    }
    if !as_json {
        return human_hint("next");
    }
    journal::set_fields(journal::Fields {
        name: name.clone().unwrap_or_default(),
        n: Some(n),
        ..Default::default()
    });
    let target = pick_target(name.as_deref())?;
    let mut eng = engine::Engine::load(&target, expect_rev.as_deref()).map_err(Fail::from)?;
    let mkt = market::Market::open().map_err(internal)?;
    let bars = eng.next(n, &mkt).map_err(Fail::from)?;
    let st = eng.status(&mkt).map_err(Fail::from)?;
    let data = json!({"bars": bars, "status": st});
    println!("{}", emit::ok("next", &data));
    Ok(())
}

/// sim_train buy [qty] [--amount A] [--note S] [--name N] [--if-rev R] [--json]
fn cmd_buy(rest: &[String]) -> CmdResult {
    let mut as_json = false;
    let mut name: Option<String> = None;
    let mut expect_rev: Option<String> = None;
    let mut qty: Option<i64> = None;
    let mut amount: Option<f64> = None;
    let mut note = String::new();
    let mut i = 0;
    while i < rest.len() {
        let mut missing = false;
        let a = rest[i].clone();
        let take = |i: &mut usize| -> Option<String> {
            *i += 1;
            rest.get(*i).cloned()
        };
        match a.as_str() {
            "--json" => as_json = true,
            "--no-color" => {}
            "--if-rev" => match take(&mut i) {
                Some(v) => expect_rev = Some(v),
                None => missing = true,
            },
            "--name" => match take(&mut i) {
                Some(v) => name = Some(v),
                None => missing = true,
            },
            "--note" => match take(&mut i) {
                Some(v) => note = v,
                None => missing = true,
            },
            "--amount" => match take(&mut i) {
                Some(v) => match v.parse::<f64>() {
                    Ok(x) => amount = Some(x),
                    Err(_) => return Err(usage(format!("--amount 须为数值：{v}"))),
                },
                None => missing = true,
            },
            s if s.starts_with("--") || s.starts_with('-') => {
                return Err(usage(format!("未知参数：{s}")));
            }
            s => {
                if qty.is_some() {
                    return Err(usage(format!("buy 不接受多个位置参数：{s}")));
                }
                match s.parse::<i64>() {
                    Ok(q) => qty = Some(q),
                    Err(_) => return Err(usage(format!("qty 须为整数：{s}"))),
                }
            }
        }
        if missing {
            return Err(usage(format!("{a} 缺少值")));
        }
        i += 1;
    }
    if !as_json {
        return human_hint("buy");
    }
    journal::set_fields(journal::Fields {
        name: name.clone().unwrap_or_default(),
        qty,
        amount,
        ..Default::default()
    });
    let target = pick_target(name.as_deref())?;
    let mut eng = engine::Engine::load(&target, expect_rev.as_deref()).map_err(Fail::from)?;
    let mkt = market::Market::open().map_err(internal)?;
    // 对齐 cmd_buy：amount 真值优先，其次 qty 真值，否则 bad_args
    let tr = if let Some(am) = amount.filter(|x| *x > 0.0) {
        eng.buy_amount(am, &note, &mkt).map_err(Fail::from)?
    } else if let Some(q) = qty.filter(|q| *q != 0) {
        eng.buy(q, &note, &mkt).map_err(Fail::from)?
    } else {
        return Err(biz("bad_args", "买入需给 qty 或 --amount"));
    };
    let st = eng.status(&mkt).map_err(Fail::from)?;
    let data = json!({"trade": tr, "status": st});
    println!("{}", emit::ok("buy", &data));
    Ok(())
}

/// sim_train sell QTY [--note S] [--name N] [--if-rev R] [--json]
fn cmd_sell(rest: &[String]) -> CmdResult {
    let mut as_json = false;
    let mut name: Option<String> = None;
    let mut expect_rev: Option<String> = None;
    let mut qty: Option<i64> = None;
    let mut note = String::new();
    let mut i = 0;
    while i < rest.len() {
        let mut missing = false;
        let a = rest[i].clone();
        let take = |i: &mut usize| -> Option<String> {
            *i += 1;
            rest.get(*i).cloned()
        };
        match a.as_str() {
            "--json" => as_json = true,
            "--no-color" => {}
            "--if-rev" => match take(&mut i) {
                Some(v) => expect_rev = Some(v),
                None => missing = true,
            },
            "--name" => match take(&mut i) {
                Some(v) => name = Some(v),
                None => missing = true,
            },
            "--note" => match take(&mut i) {
                Some(v) => note = v,
                None => missing = true,
            },
            s if s.starts_with("--") || s.starts_with('-') => {
                return Err(usage(format!("未知参数：{s}")));
            }
            s => {
                if qty.is_some() {
                    return Err(usage(format!("sell 不接受多个位置参数：{s}")));
                }
                match s.parse::<i64>() {
                    Ok(q) => qty = Some(q),
                    Err(_) => return Err(usage(format!("qty 须为整数：{s}"))),
                }
            }
        }
        if missing {
            return Err(usage(format!("{a} 缺少值")));
        }
        i += 1;
    }
    if !as_json {
        return human_hint("sell");
    }
    let Some(q) = qty else {
        // argparse required positional -> exit 2
        return Err(usage("the following arguments are required: qty"));
    };
    journal::set_fields(journal::Fields {
        name: name.clone().unwrap_or_default(),
        qty: Some(q),
        ..Default::default()
    });
    let target = pick_target(name.as_deref())?;
    let mut eng = engine::Engine::load(&target, expect_rev.as_deref()).map_err(Fail::from)?;
    let mkt = market::Market::open().map_err(internal)?;
    let tr = eng.sell(q, &note, &mkt).map_err(Fail::from)?;
    let st = eng.status(&mkt).map_err(Fail::from)?;
    let data = json!({"trade": tr, "status": st});
    println!("{}", emit::ok("sell", &data));
    Ok(())
}

/// sim_train finish [--name N] [--if-rev R] [--json]
fn cmd_finish(rest: &[String]) -> CmdResult {
    let mut as_json = false;
    let mut name: Option<String> = None;
    let mut expect_rev: Option<String> = None;
    let mut i = 0;
    while i < rest.len() {
        let mut missing = false;
        let a = rest[i].clone();
        let take = |i: &mut usize| -> Option<String> {
            *i += 1;
            rest.get(*i).cloned()
        };
        match a.as_str() {
            "--json" => as_json = true,
            "--no-color" => {}
            "--if-rev" => match take(&mut i) {
                Some(v) => expect_rev = Some(v),
                None => missing = true,
            },
            "--name" => match take(&mut i) {
                Some(v) => name = Some(v),
                None => missing = true,
            },
            s if s.starts_with("--") || s.starts_with('-') => {
                return Err(usage(format!("未知参数：{s}")));
            }
            s => return Err(usage(format!("finish 不接受位置参数：{s}"))),
        }
        if missing {
            return Err(usage(format!("{a} 缺少值")));
        }
        i += 1;
    }
    if !as_json {
        return human_hint("finish");
    }
    journal::set_fields(journal::Fields {
        name: name.clone().unwrap_or_default(),
        ..Default::default()
    });
    let target = pick_target(name.as_deref())?;
    let mut eng = engine::Engine::load(&target, expect_rev.as_deref()).map_err(Fail::from)?;
    let mkt = market::Market::open().map_err(internal)?;
    let result = eng.finish().map_err(Fail::from)?;
    let st = eng.status(&mkt).map_err(Fail::from)?;
    let data = json!({"result": result, "status": st});
    println!("{}", emit::ok("finish", &data));
    Ok(())
}

/// sim_train replay [--name N] [--if-rev R] [--json]
fn cmd_replay(rest: &[String]) -> CmdResult {
    let mut as_json = false;
    let mut name: Option<String> = None;
    let mut expect_rev: Option<String> = None;
    let mut i = 0;
    while i < rest.len() {
        let mut missing = false;
        let a = rest[i].clone();
        let take = |i: &mut usize| -> Option<String> {
            *i += 1;
            rest.get(*i).cloned()
        };
        match a.as_str() {
            "--json" => as_json = true,
            "--no-color" => {}
            "--if-rev" => match take(&mut i) {
                Some(v) => expect_rev = Some(v),
                None => missing = true,
            },
            "--name" => match take(&mut i) {
                Some(v) => name = Some(v),
                None => missing = true,
            },
            s if s.starts_with("--") || s.starts_with('-') => {
                return Err(usage(format!("未知参数：{s}")));
            }
            s => return Err(usage(format!("replay 不接受位置参数：{s}"))),
        }
        if missing {
            return Err(usage(format!("{a} 缺少值")));
        }
        i += 1;
    }
    if !as_json {
        return human_hint("replay");
    }
    journal::set_fields(journal::Fields {
        name: name.clone().unwrap_or_default(),
        ..Default::default()
    });
    let target = pick_target(name.as_deref())?;
    let mut eng = engine::Engine::load(&target, expect_rev.as_deref()).map_err(Fail::from)?;
    let mkt = market::Market::open().map_err(internal)?;
    let previous = eng.replay().map_err(Fail::from)?;
    let st = eng.status(&mkt).map_err(Fail::from)?;
    let data = json!({"previous": previous, "status": st});
    println!("{}", emit::ok("replay", &data));
    Ok(())
}
