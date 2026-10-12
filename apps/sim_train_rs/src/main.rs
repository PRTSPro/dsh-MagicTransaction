//! sim_train 迁 Rust —— 12 命令：JSON 机器接口 + 人读视图双分支（批次 3）。
//! 输出结构对齐 Python Output：业务执行 → data 恒 set_last（供记账）→
//! as_json 打 envelope、人读打 text（color_enabled 决定上色；非 tty 自动无色）。
//! 退出码：argparse 用法错 -> 2；SimError 族/not_found -> 1；兜底 -> 3（code=internal）。
//! 记账对齐 _journal_cli：_SKIP_JOURNAL 跳过；exit 2 不记；LAST 缺失不记。
#![allow(linker_messages)] // MSVC link.exe stdout noise
mod curve;
mod emit;
mod engine;
mod journal;
mod locking;
mod market;
mod render;
mod session;
mod timefmt;
mod tui;
mod views;
mod watch;
mod web;

use std::process::ExitCode;

use serde_json::{Value, json};

use crate::render::{Palette, color_enabled, group_fixed};

/// 顶层用法（2026-09-30 CLI 审计 P1-4）：此前 `sim_train --help` 只回一行"未知命令"，
/// 15 个命令 / 30 个旗标的参数面只能读源码 —— Agent 无法发现参数。
const USAGE: &str = "\
sim_train —— A-data 交易模拟训练（Rust 侧；Python 版 apps/sim_train 为回退实现）

用法：sim_train <命令> [参数] [--json]

命令与关键参数：
  new      新建会话    -c/--code <码> -s/--start <YYYYMMDD> -e/--end <YYYYMMDD>
                       [--freq day] [--capital N] [--commission R] [--slippage BP]
                       [--ignore-suspension] [--ignore-price-limit] [--limit-tol T]
                       [--name N] [--note T]
  list     会话清单
  status   当前会话状态 [--name N]
  next     推进一根 K  [--name N]
  buy      买入         <qty> | --amount N  [--note T] [--name N]
  sell     卖出         <qty> [--note T] [--name N]
  finish   结算         [--name N]
  replay   重放         [--name N]
  report   对比报表     [--name N]          (--out 导出未迁 Rust，见下注)
  curve    资金曲线     -c/--codes A,B -f/--freq day [-s D] [-e D] [--height N]
                       [--width N] [--stacked] [--style S] [--smooth N]
  rm       删除会话     [名字] [-y/--yes]
  journal  操作台账     [--since T] [--limit N] [--session S] [--since-seq N]
                       [--actor A] [--source S]
  watch    实时监听     [--session S] [--since-seq N] [--follow] [--once] [--poll S]
                       [--timeout S] [--cursor C] [--actor A] [--source S] [--limit N]
  tui      交互面板     [--name N] [--full] [--clear] [--no-tui]（非 tty 自动降级）
  serve    本地 Web     [--host H] [--port P] [--name N] [--token] [--rotate-token]
                       [--no-auth] [--quiet]

全局：--json（envelope schema=1 走 stdout）｜--no-color｜--if-rev <rev>（乐观锁）
退出码：0 成功 / 1 业务拒绝 / 2 用法错误 / 3 内部错误
注：ind（指标形态训练·交互答题）仍在 Python 侧 apps/sim_train，未迁 Rust；
    report --out（.csv/.md 导出）同样未迁 —— 故 report 行已去掉该旗标，传入时按
    bad_args 拒绝并提示走 Python 版（2026-10-01 全项目 review：此前 USAGE 宣传
    `[--out x.csv|x.md]` 而实现恒 bad_args，文档与实现不符）。";

struct Fail {
    code: &'static str,
    msg: String,
    exit: u8,
}

fn usage(msg: impl Into<String>) -> Fail {
    Fail {
        code: "bad_args",
        msg: msg.into(),
        exit: 2,
    }
}

fn biz(code: &'static str, msg: impl Into<String>) -> Fail {
    Fail {
        code,
        msg: msg.into(),
        exit: 1,
    }
}

fn internal(msg: impl Into<String>) -> Fail {
    Fail {
        code: "internal",
        msg: msg.into(),
        exit: 3,
    }
}

impl From<String> for Fail {
    fn from(msg: String) -> Fail {
        if msg.starts_with("OSError: NotFound") {
            biz("not_found", msg)
        } else if let Some(m) = msg.strip_prefix("bad_args: ") {
            biz("bad_args", m)
        } else if let Some(m) = msg.strip_prefix("not_found: ") {
            biz("not_found", m)
        } else if let Some(m) = msg.strip_prefix("conflict: ") {
            biz("conflict", m)
        } else if let Some(m) = msg.strip_prefix("finished: ") {
            biz("finished", m)
        } else if let Some(m) = msg.strip_prefix("not_started: ") {
            biz("not_started", m)
        } else if let Some(m) = msg.strip_prefix("rejected: ") {
            biz("rejected", m)
        } else if let Some(m) = msg.strip_prefix("error: ") {
            biz("error", m)
        } else if msg.starts_with("ValueError: ") || msg.starts_with("TypeError: ") {
            internal(msg)
        } else if let Some(m) = msg.strip_prefix("internal: ") {
            internal(m)
        } else {
            internal(msg)
        }
    }
}

type CmdResult = Result<(), Fail>;

/// 进程入口：**先接统一日志**（契约 .agents\docs\日志系统.md §4.2）——init（幂等、永不 panic、
/// 失败降级 console）→ 一条 info（含子命令名）→ 返回前 finish(rc)（写 run.finish，flush）。
/// 原 main 主体**一行未改**，只是挪进 dispatch()，好让所有分支（含无参/--help/bad_args）的 rc 都落账。
///
/// ⚠️ 人读/机器输出与退出码逐字节不变：dispatch 仍把原 ExitCode 原样返回给 main。
fn main() -> ExitCode {
    // ⚠️ 不打 console 行（2026-10-12 实测修正）：本 crate 的 tests/human_contract.rs 把
    // stdout+stderr 与 golden **逐字节**比对，接入时多打一行 "sim_train <cmd>" 直接 rc=101。
    // 命令名不丢：run.start 的 data.argv 已含它。
    adata_log::init("sim_train");
    let ec = dispatch();
    adata_log::finish(code_of(&ec));
    ec
}

/// ExitCode → 数值码（rc 落账用）。
///
/// 为什么不直接取值：stable（本机 1.98.1 实测）上 ExitCode **没有公开取值接口**
/// （exit_code() 不存在，编译期实测 E0599），而 pool 子命令的分派落在 pool.rs —— 本次
/// 只允许改 main.rs。值域由 CLI接口规范 §2 钉死（0 成功 / 1 业务失败 / 2 bad_args / 3 内部错误），
/// 故按值域比对即可。**退出码本身一个比特都没改**（main 原样返回 dispatch 的 ExitCode）。
fn code_of(ec: &ExitCode) -> i32 {
    if *ec == ExitCode::SUCCESS {
        0
    } else if *ec == ExitCode::from(1) {
        1
    } else if *ec == ExitCode::from(2) {
        2
    } else {
        3
    }
}

fn dispatch() -> ExitCode {
    let argv: Vec<String> = std::env::args().skip(1).collect();
    // 顶层帮助（2026-09-30 CLI 审计 P1-4）：--help/help/-h 打用法退出 0；无参打用法+错误退出 2
    if matches!(
        argv.first().map(|s| s.as_str()),
        Some("-h" | "--help" | "help")
    ) {
        println!("{USAGE}");
        return ExitCode::SUCCESS;
    }
    if argv.is_empty() {
        let f = Fail {
            code: "bad_args",
            msg: "缺少命令（--help 看用法）".into(),
            exit: 2,
        };
        print_fail("", &f, false);
        println!("{USAGE}");
        return ExitCode::from(2);
    }
    let cmd = argv[0].clone();
    let rest = &argv[1..];
    // 子命令级帮助：sim_train <cmd> --help（此前会落到各 cmd 的"未知参数"分支）
    if rest.iter().any(|a| a == "-h" || a == "--help") {
        println!("{USAGE}");
        return ExitCode::SUCCESS;
    }
    let as_json = rest.iter().any(|a| a == "--json");

    let res: CmdResult = match cmd.as_str() {
        "list" => cmd_list(rest),
        "journal" => cmd_journal(rest),
        "status" => cmd_status(rest),
        "report" => cmd_report(rest),
        "curve" => cmd_curve(rest),
        "rm" => cmd_rm(rest),
        "new" => cmd_new(rest),
        "next" => cmd_next(rest),
        "buy" => cmd_buy(rest),
        "sell" => cmd_sell(rest),
        "finish" => cmd_finish(rest),
        "replay" => cmd_replay(rest),
        "watch" => watch::cmd(rest),
        "tui" => tui::cmd(rest),
        "serve" => web::cmd(rest),
        other => Err(usage(format!(
            "未知命令：{other}（已实现：list journal status report curve rm new next buy sell finish replay watch tui serve）"
        ))),
    };

    let exit = match &res {
        Ok(()) => 0u8,
        Err(f) => {
            print_fail(&cmd, f, as_json);
            f.exit
        }
    };
    record_cli(&cmd, &res);
    ExitCode::from(exit)
}

fn print_fail(cmd: &str, f: &Fail, as_json: bool) {
    if as_json {
        println!("{}", emit::fail(cmd, f.code, &f.msg));
    } else {
        eprintln!("{}", f.msg);
    }
}

/// 统一出口：data 恒入 LAST（记账），按 as_json 分流打印
fn out(cmd: &str, data: &Value, text: &str, as_json: bool) {
    let envelope = emit::ok(cmd, data); // 内部 set_last
    if as_json {
        println!("{envelope}");
    } else {
        // P0：单块人读输出硬上限 60 行（正常块恒不触发）
        println!("{}", render::cap_block(text, 60));
    }
}

fn record_cli(cmd: &str, res: &CmdResult) {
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
                return;
            };
            let summary = journal::summarize_of(&command, &data);
            let rev = data
                .get("status")
                .and_then(|s| s.get("rev"))
                .and_then(Value::as_i64);
            let _ = journal::record(&name, &cmdline, true, &summary, rev, "cli");
        }
        Err(f) => {
            let _ = emit::take_last();
            if f.exit == 3 {
                let _ = journal::record(&name, &cmdline, false, "内部错误", None, "cli");
            } else {
                let _ = journal::record(&name, &cmdline, false, &f.msg, None, "cli");
            }
        }
    }
}

fn pal_of(no_color: bool) -> Palette {
    Palette::new(color_enabled(no_color))
}

fn pick_target(name: Option<&str>) -> Result<String, Fail> {
    let target = name
        .filter(|s| !s.is_empty())
        .map(str::to_string)
        .or_else(session::current_name);
    target.ok_or_else(|| biz("no_session", "没有当前会话：先 new，或用 --name 指定"))
}

fn open_or_fail(_cmd: &str, name: &str) -> Result<Value, Fail> {
    match session::open_file(name) {
        Ok(f) => Ok(f),
        Err(e) => {
            if e.starts_with("OSError: NotFound") || e.starts_with("not_found: ") {
                let m = e
                    .strip_prefix("not_found: ")
                    .map(|x| x.to_string())
                    .unwrap_or(e);
                Err(biz("not_found", m))
            } else {
                Err(internal(e))
            }
        }
    }
}

fn cmd_list(rest: &[String]) -> CmdResult {
    let (mut as_json, mut no_color) = (false, false);
    for a in rest {
        match a.as_str() {
            "--json" => as_json = true,
            "--no-color" => no_color = true,
            "--if-rev" => {}
            s if s.starts_with("--") => return Err(usage(format!("未知参数：{s}"))),
            s => return Err(usage(format!("list 不接受位置参数：{s}"))),
        }
    }
    let cur = session::current_name();
    let mkt = market::Market::open().map_err(internal)?;
    let names = session::list_names();
    let items: Vec<Value> = names
        .iter()
        .map(|n| session::list_item(n, cur.as_deref(), &mkt))
        .collect();
    let pal = pal_of(no_color);
    let text = if items.is_empty() {
        "（暂无会话）".to_string()
    } else {
        views::sessions_view(&items, cur.as_deref(), &pal)
    };
    let data = json!({"sessions": items, "current": cur});
    out("list", &data, &text, as_json);
    Ok(())
}

fn cmd_journal(rest: &[String]) -> CmdResult {
    let mut as_json = false;
    let mut no_color = false;
    let mut since: Option<String> = None;
    let mut limit: Option<i64> = None;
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
            "--no-color" => no_color = true,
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
                    Ok(n) => limit = Some(n),
                    Err(_) => return Err(usage(format!("--limit 须为整数：{v}"))),
                },
                None => missing = true,
            },
            "--since-seq" => match take(&mut i) {
                Some(v) => match v.parse::<i64>() {
                    Ok(n) => since_seq = Some(n),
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
    let since = since.filter(|s| !s.is_empty());
    let sess = sess.filter(|s| !s.is_empty());
    let actor = actor.filter(|s| !s.is_empty());
    let source = source.filter(|s| !s.is_empty());
    let entries = journal::read(
        since.as_deref(),
        limit.unwrap_or(if render::sidebar_compact() { 20 } else { 50 }),
        sess.as_deref(),
        since_seq,
        actor.as_deref(),
        source.as_deref(),
    )
    .map_err(internal)?;
    let pal = pal_of(no_color);
    let path = journal::path_str();
    let text = if entries.is_empty() {
        "（台账为空）".to_string()
    } else {
        let mut rows: Vec<Vec<String>> = Vec::new();
        for e in &entries {
            let seq = e
                .get("seq")
                .map(Value::to_string)
                .unwrap_or_else(|| "-".into());
            let ts = e.get("ts").and_then(Value::as_str).unwrap_or("");
            let tshort: String = ts.chars().skip(11).collect();
            let actor_cn = if e.get("actor").and_then(Value::as_str) == Some("agent") {
                "Agent"
            } else {
                "使用者"
            };
            let src = e.get("source").and_then(Value::as_str).unwrap_or("");
            let sn = e.get("session").and_then(Value::as_str).unwrap_or("");
            let c = e.get("cmd").and_then(Value::as_str).unwrap_or("");
            let rev = match e.get("rev") {
                None | Some(Value::Null) => "-".to_string(),
                Some(v) => format!("rev{v}"),
            };
            let ok = if e.get("ok").and_then(Value::as_bool).unwrap_or(false) {
                "OK"
            } else {
                "FAIL"
            };
            let summary = e.get("summary").and_then(Value::as_str).unwrap_or("");
            let summ: String = summary.chars().take(40).collect();
            rows.push(vec![
                seq,
                tshort,
                actor_cn.to_string(),
                src.to_string(),
                sn.to_string(),
                c.to_string(),
                rev,
                ok.to_string(),
                summ,
            ]);
        }
        let table = render::table(
            &[
                "seq",
                "时间",
                "操作者",
                "通道",
                "会话",
                "命令",
                "版本",
                "结果",
                "摘要",
            ],
            &rows,
            &[
                "right", "left", "left", "left", "left", "left", "right", "left", "left",
            ],
            None,
            None,
        );
        format!("{}{}{}", pal.bold(&format!("操作台账 {path}")), "\n", table)
    };
    let count = entries.len();
    let data = json!({"entries": entries, "path": path, "count": count});
    out("journal", &data, &text, as_json);
    Ok(())
}

fn cmd_status(rest: &[String]) -> CmdResult {
    let (mut as_json, mut no_color) = (false, false);
    let mut name: Option<String> = None;
    let mut i = 0;
    while i < rest.len() {
        let mut missing = false;
        match rest[i].as_str() {
            "--json" => as_json = true,
            "--no-color" => no_color = true,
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
    let target = pick_target(name.as_deref())?;
    let file = open_or_fail("status", &target)?;
    let mkt = market::Market::open().map_err(internal)?;
    let st = session::status_of(&target, &file, &mkt).map_err(internal)?;
    let config = session::config_of(&file).unwrap_or(Value::Null);
    let trades = session::trades_of(&file).unwrap_or_default();
    let pal = pal_of(no_color);
    let cfg_ref = if config.is_null() {
        None
    } else {
        Some(&config)
    };
    let text = views::status_view(&st, cfg_ref, &pal);
    let data = json!({"status": st, "config": config, "trades": trades});
    out("status", &data, &text, as_json);
    Ok(())
}

fn cmd_report(rest: &[String]) -> CmdResult {
    let (mut as_json, mut no_color) = (false, false);
    let mut name: Option<String> = None;
    let mut i = 0;
    while i < rest.len() {
        let mut missing = false;
        match rest[i].as_str() {
            "--json" => as_json = true,
            "--no-color" => no_color = true,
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
    let target = pick_target(name.as_deref())?;
    let file = open_or_fail("report", &target)?;
    let mkt = market::Market::open().map_err(internal)?;
    let rows = session::report_rows_of(&target, &file, &mkt).map_err(internal)?;
    let config = session::config_of(&file).unwrap_or(Value::Null);
    let code = config
        .get("code")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string();
    let code_name = mkt.info(&code).0.unwrap_or_default();
    // P0：侧边栏档报表最多显示最近 10 次尝试
    let mut rows = rows;
    if render::sidebar_compact() && rows.len() > 10 {
        let n = rows.len() - 10;
        rows.drain(..n);
    }
    let pal = pal_of(no_color);
    let cfg_ref = if config.is_null() {
        None
    } else {
        Some(&config)
    };
    let text = if rows.is_empty() {
        "尚无记录：先 next 推进、finish 结算，再来看对比".to_string()
    } else {
        views::report_view(&rows, Some(&target), cfg_ref, &pal, &code_name)
    };
    let data = if rows.is_empty() {
        json!({"session": target, "rows": rows})
    } else {
        json!({"session": target, "rows": rows, "exported": Value::Null})
    };
    out("report", &data, &text, as_json);
    Ok(())
}
fn cmd_curve(rest: &[String]) -> CmdResult {
    let (mut as_json, mut no_color) = (false, false);
    let mut codes: Option<String> = None;
    let mut freq = String::from("day");
    let mut start = String::new();
    let mut end = String::new();
    let mut smooth: i64 = 5;
    let mut height: Option<usize> = None;
    let mut width_arg: usize = 0;
    let mut stacked = false;
    let mut style = String::from("braille");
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
            "--no-color" => no_color = true,
            "--if-rev" => {
                i += 1;
            }
            "--stacked" => stacked = true,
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
            "--height" => match take(&mut i) {
                Some(v) => match v.parse::<usize>() {
                    Ok(n) => height = Some(n),
                    Err(_) => return Err(usage(format!("--height 须为整数：{v}"))),
                },
                None => missing = true,
            },
            "--width" => match take(&mut i) {
                Some(v) => match v.parse::<usize>() {
                    Ok(n) => width_arg = n,
                    Err(_) => return Err(usage(format!("--width 须为整数：{v}"))),
                },
                None => missing = true,
            },
            "--style" => match take(&mut i) {
                Some(v) => {
                    if !["braille", "line", "quarter"].contains(&v.as_str()) {
                        return Err(usage(format!("--style 无效：{v}（braille/line/quarter）")));
                    }
                    style = v;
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
    let Some(codes_raw) = codes else {
        return Err(usage("the following arguments are required: -c/--codes"));
    };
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
    let pal = pal_of(no_color);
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
    let freq_cn = views::freq_cn(&freq);
    let mut title = format!("净值曲线对比 · {freq_cn}   {d0} ~ {d1}   起点=1.000");
    if smooth > 1 {
        title.push_str(&format!("   {smooth} 点均线"));
    }
    let width = if width_arg > 0 {
        width_arg
    } else {
        render::auto_width(72, 12, 40, 200)
    };
    // 人读路把 points 对象转为 [time, nav]（对齐 Python curve.py 的 zip 产出）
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
                        json!([time, nav])
                    })
                    .collect();
                o.insert("points".into(), Value::Array(arr));
            }
            t
        })
        .collect();
    let mut text = views::curve_view(
        &read_series,
        &pal,
        height.unwrap_or(if render::sidebar_compact() { 10 } else { 16 }),
        width,
        &title,
        1.0,
        stacked,
        &style,
    );
    if series.len() > 1 {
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
        let rows: Vec<Vec<String>> = series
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
                    render::fmt_pct(s.get("total_return").and_then(Value::as_f64), 2, true),
                    render::fmt_pct(s.get("max_drawdown").and_then(Value::as_f64), 2, false),
                    format!(
                        "{:.3}",
                        s.get("high").and_then(Value::as_f64).unwrap_or(0.0)
                    ),
                    format!("{:.3}", s.get("low").and_then(Value::as_f64).unwrap_or(0.0)),
                ]
            })
            .collect();
        text.push('\n');
        text.push_str(&render::table(&headers, &rows, &aligns, None, None));
        text.push_str(&format!(
            "{}  口径：起价/终价 = 后复权收盘价（元）；净值 = 终价 ÷ 起价（起点 1.000）；净值高/低 = 区间内净值极值",
            "\n"
        ));
        let lead = &series[0];
        let lead_ret = lead
            .get("total_return")
            .and_then(Value::as_f64)
            .unwrap_or(0.0);
        let lead_code = lead.get("code").and_then(Value::as_str).unwrap_or("");
        for s in series.iter().skip(1) {
            let other = s.get("code").and_then(Value::as_str).unwrap_or("");
            let r = s.get("total_return").and_then(Value::as_f64).unwrap_or(0.0);
            let diff = lead_ret - r;
            let (who, whom) = if diff >= 0.0 {
                (lead_code, other)
            } else {
                (other, lead_code)
            };
            text.push_str(&format!(
                "{}  相对强弱：{} 领先 {} {}",
                "\n",
                who,
                whom,
                render::fmt_pct(Some(diff.abs()), 2, false)
            ));
        }
    }
    let trimmed: Vec<Value> = series
        .iter()
        .map(|s| {
            let mut t = s.clone();
            if let Some(o) = t.as_object_mut() {
                o.remove("mark");
                o.remove("color");
            }
            t
        })
        .collect();
    let mut data = meta;
    data["series"] = Value::Array(trimmed);
    out("curve", &data, &text, as_json);
    Ok(())
}

fn cmd_rm(rest: &[String]) -> CmdResult {
    let mut as_json = false;
    let mut yes = false;
    let mut name: Option<String> = None;
    for a in rest {
        match a.as_str() {
            "--json" => as_json = true,
            "--no-color" => {}
            "--if-rev" => {}
            "-y" | "--yes" => yes = true,
            s if s.starts_with("--") || s.starts_with('-') => {
                return Err(usage(format!("未知参数：{s}")));
            }
            s => {
                if name.is_some() {
                    return Err(usage(format!("rm 不接受多个位置参数：{s}")));
                }
                name = Some(s.to_string());
            }
        }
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
        return Err(biz("bad_args", "非交互环境请加 -y/--yes 确认"));
    }
    let removed = session::delete_session(&target)?;
    let text = format!("已删除 {removed}");
    let data = json!({"name": target, "removed": removed});
    out("rm", &data, &text, as_json);
    Ok(())
}

fn cmd_new(rest: &[String]) -> CmdResult {
    let (mut as_json, mut no_color) = (false, false);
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
            "--no-color" => no_color = true,
            "--if-rev" => {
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
    let (Some(code), Some(start_raw), Some(end_raw)) = (code, start, end) else {
        return Err(usage(
            "the following arguments are required: -c/--code, -s/--start, -e/--end",
        ));
    };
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
    let mut warnings: Vec<String> = Vec::new();
    let bars = mkt
        .bars(&code, &freq, &cfg.end, &cfg.start)
        .map_err(internal)?;
    if let Some((_, Some(close))) = bars.into_iter().next() {
        let lot = cfg.fees.lot;
        // 滑点口径唯一来源 = sim_core::Pf::eff_price（2026-10-01 review #69：此前此处
        // 手抄一份公式，改一处漏一处会让"够不够 1 手"的提示与实际成交价不一致）
        let need = sim_core::portfolio::Pf::eff_price(close, cfg.fees.slippage_bp) * lot as f64;
        if cfg.capital < need {
            warnings.push(format!(
                "资金 {} 不足 1 手（首根收盘约 {:.2}，1 手约需 {}）：买入会失败，建议提高 -k",
                group_fixed(cfg.capital, 0),
                close,
                group_fixed(need, 0)
            ));
        }
    }
    let config = cfg.to_value();
    let pal = pal_of(no_color);
    let cons_zero = if cfg.rules.zero_vol {
        "停牌不可成交"
    } else {
        "停牌可成交（约束已关闭）"
    };
    let cons_limit = if cfg.rules.limit {
        format!(
            "涨跌停不可成交(tol {})",
            render::fmt_pct(Some(cfg.rules.limit_tol), 2, false)
        )
    } else {
        "涨跌停不限制（约束已关闭）".to_string()
    };
    let mut text_lines = vec![
        pal.bold(&format!("已创建会话 {sname}")),
        format!(
            "  {}  {}  {}~{}   资金 {}   佣金 {:.5} / 滑点 {}bp",
            cfg.code,
            cfg.freq,
            cfg.start,
            cfg.end,
            group_fixed(cfg.capital, 0),
            commission,
            render::fmt_py_float(slippage)
        ),
        format!("  约束：{cons_zero} / {cons_limit}"),
    ];
    for w in &warnings {
        text_lines.push(pal.yellow(&format!("  ⚠ {w}")));
    }
    text_lines.push(views::status_view(&st, Some(&config), &pal));
    let text = text_lines.join("\n");
    let data = json!({
        "session": sname,
        "config": config,
        "status": st,
        "warnings": warnings,
    });
    out("new", &data, &text, as_json);
    Ok(())
}
fn cmd_next(rest: &[String]) -> CmdResult {
    let (mut as_json, mut no_color) = (false, false);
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
            "--no-color" => no_color = true,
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
    let config = eng.config.clone();
    let pal = pal_of(no_color);
    let text = if bars.is_empty() {
        format!(
            "{}\n{}",
            pal.yellow("已到区间末尾，没有新 K 线（可 finish 结算）"),
            views::status_view(&st, Some(&config), &pal)
        )
    } else {
        let flags_fn = |b: &Value| eng.flags_for(b, &mkt);
        format!(
            "{}\n{}",
            views::bars_view(&bars, Some(&flags_fn), &pal, 5, "K 线（已揭示）"),
            views::status_view(&st, Some(&config), &pal)
        )
    };
    let data = json!({"bars": bars, "status": st});
    out("next", &data, &text, as_json);
    Ok(())
}

fn cmd_buy(rest: &[String]) -> CmdResult {
    let (mut as_json, mut no_color) = (false, false);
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
            "--no-color" => no_color = true,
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
    journal::set_fields(journal::Fields {
        name: name.clone().unwrap_or_default(),
        qty,
        amount,
        ..Default::default()
    });
    let target = pick_target(name.as_deref())?;
    let mut eng = engine::Engine::load(&target, expect_rev.as_deref()).map_err(Fail::from)?;
    let mkt = market::Market::open().map_err(internal)?;
    let tr = if let Some(am) = amount.filter(|x| *x > 0.0) {
        eng.buy_amount(am, &note, &mkt).map_err(Fail::from)?
    } else if let Some(q) = qty.filter(|q| *q != 0) {
        eng.buy(q, &note, &mkt).map_err(Fail::from)?
    } else {
        return Err(biz("bad_args", "买入需给 qty 或 --amount"));
    };
    let st = eng.status(&mkt).map_err(Fail::from)?;
    let config = eng.config.clone();
    let pal = pal_of(no_color);
    let qty_s = group_fixed(tr.get("qty").and_then(Value::as_f64).unwrap_or(0.0), 0);
    let price = tr.get("price").and_then(Value::as_f64).unwrap_or(0.0);
    let fee = tr.get("fee").and_then(Value::as_f64).unwrap_or(0.0);
    let time = tr.get("time").and_then(Value::as_str).unwrap_or("");
    let text = format!(
        "{}   费用 {}   于 {time}\n{}",
        pal.red(&format!("买入 {qty_s} 股 @ {}", group_fixed(price, 4))),
        group_fixed(fee, 2),
        views::status_view(&st, Some(&config), &pal)
    );
    let data = json!({"trade": tr, "status": st});
    out("buy", &data, &text, as_json);
    Ok(())
}

fn cmd_sell(rest: &[String]) -> CmdResult {
    let (mut as_json, mut no_color) = (false, false);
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
            "--no-color" => no_color = true,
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
    let Some(q) = qty else {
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
    let config = eng.config.clone();
    let pal = pal_of(no_color);
    let qty_s = group_fixed(tr.get("qty").and_then(Value::as_f64).unwrap_or(0.0), 0);
    let price = tr.get("price").and_then(Value::as_f64).unwrap_or(0.0);
    let fee = tr.get("fee").and_then(Value::as_f64).unwrap_or(0.0);
    let pnl = tr.get("pnl").and_then(Value::as_f64).unwrap_or(0.0);
    let time = tr.get("time").and_then(Value::as_str).unwrap_or("");
    let pnl_txt = format!(
        "{}{}",
        if pnl >= 0.0 { "+" } else { "" },
        group_fixed(pnl, 2)
    );
    let text = format!(
        "{}   费用 {}   本笔盈亏 {}   于 {time}\n{}",
        pal.green(&format!("卖出 {qty_s} 股 @ {}", group_fixed(price, 4))),
        group_fixed(fee, 2),
        pnl_txt,
        views::status_view(&st, Some(&config), &pal)
    );
    let data = json!({"trade": tr, "status": st});
    out("sell", &data, &text, as_json);
    Ok(())
}

fn cmd_finish(rest: &[String]) -> CmdResult {
    let (mut as_json, mut no_color) = (false, false);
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
            "--no-color" => no_color = true,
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
    journal::set_fields(journal::Fields {
        name: name.clone().unwrap_or_default(),
        ..Default::default()
    });
    let target = pick_target(name.as_deref())?;
    let mut eng = engine::Engine::load(&target, expect_rev.as_deref()).map_err(Fail::from)?;
    let mkt = market::Market::open().map_err(internal)?;
    let result = eng.finish().map_err(Fail::from)?;
    let st = eng.status(&mkt).map_err(Fail::from)?;
    let pal = pal_of(no_color);
    let text = views::result_view(&result, &pal);
    let data = json!({"result": result, "status": st});
    out("finish", &data, &text, as_json);
    Ok(())
}

fn cmd_replay(rest: &[String]) -> CmdResult {
    let (mut as_json, mut no_color) = (false, false);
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
            "--no-color" => no_color = true,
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
    journal::set_fields(journal::Fields {
        name: name.clone().unwrap_or_default(),
        ..Default::default()
    });
    let target = pick_target(name.as_deref())?;
    let mut eng = engine::Engine::load(&target, expect_rev.as_deref()).map_err(Fail::from)?;
    let mkt = market::Market::open().map_err(internal)?;
    let previous = eng.replay().map_err(Fail::from)?;
    let st = eng.status(&mkt).map_err(Fail::from)?;
    let _ = no_color;
    let settled = previous
        .get("settled")
        .and_then(Value::as_bool)
        .unwrap_or(true);
    let head = if settled {
        format!(
            "第 {} 次结算：收益 {}（买入持有 {}，成交 {} 笔）",
            previous.get("attempt").and_then(Value::as_i64).unwrap_or(0),
            render::fmt_pct(
                previous.get("total_return").and_then(Value::as_f64),
                2,
                true
            ),
            render::fmt_pct(
                previous.get("buy_hold_return").and_then(Value::as_f64),
                2,
                true
            ),
            previous.get("trades").and_then(Value::as_i64).unwrap_or(0),
        )
    } else {
        format!(
            "第 {} 次尝试尚未推进（0 根），未产生结算记录",
            previous.get("attempt").and_then(Value::as_i64).unwrap_or(0),
        )
    };
    let text = format!(
        "{head}\n已重置为第 {} 次尝试，同一行情重练。next 开始。",
        st.get("attempt").and_then(Value::as_i64).unwrap_or(0)
    );
    let data = json!({"previous": previous, "status": st});
    out("replay", &data, &text, as_json);
    Ok(())
}
