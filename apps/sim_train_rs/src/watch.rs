//! watch —— Agent 感知的推送通道（对齐 watch.py）：等台账新条目，出现即返回。
//! 退出码：0=有事件已输出 / 2=超时（timeout>0 时）；watch 在 _SKIP_JOURNAL（自身不记账）。
//! 实现差注记：Python 用字节偏移 Tailer 增量读，Rust 走全量 read + seq 过滤 ——
//! 本台账量级（KB~MB）下轮询 0.3s 语义等价（部分写行由 read 容错跳过）。
use std::time::{Duration, Instant};

use serde_json::{Value, json};

use crate::Fail;
use crate::journal;

fn who(e: &Value) -> &'static str {
    if e.get("actor").and_then(Value::as_str) == Some("agent") {
        "Agent"
    } else {
        "使用者"
    }
}

fn human_line(e: &Value) -> String {
    let mark = if e.get("ok").and_then(Value::as_bool).unwrap_or(false) {
        "✓"
    } else {
        "✗"
    };
    let ts = e
        .get("ts")
        .and_then(Value::as_str)
        .map(str::to_string)
        .unwrap_or_default();
    let t: String = ts.chars().skip(11).collect();
    let summary = e.get("summary").and_then(Value::as_str).unwrap_or("");
    format!(
        "[{}] {} [{}] {} {mark} {summary}",
        t,
        who(e),
        e.get("source").and_then(Value::as_str).unwrap_or(""),
        e.get("cmd").and_then(Value::as_str).unwrap_or(""),
    )
}

/// 起点序号：显式 since_seq（整数 / now 系 / start 系）> 游标 > 从头回放
fn resolve_start(since_seq: Option<&str>, cursor: &str) -> i64 {
    if let Some(s0) = since_seq {
        let s = s0.trim();
        if s.is_empty() {
            // 空串 = 未给值路径不会到这；保持游标逻辑
        } else {
            let low = s.to_ascii_lowercase();
            if matches!(low.as_str(), "now" | "end" | "tail" | "last") {
                return journal::last_seq();
            }
            if matches!(low.as_str(), "start" | "head" | "all") {
                return 0;
            }
            if let Ok(n) = s.parse::<i64>() {
                return n;
            }
        }
    }
    // 无游标 = 本 Agent 从没读过 → 从头回放（静默漏历史的反面）
    journal::get_cursor(cursor).unwrap_or_default()
}

pub fn cmd(rest: &[String]) -> Result<(), Fail> {
    let mut as_json = false;
    let mut follow = false;
    let mut timeout: f64 = 300.0;
    let mut actor: Option<String> = None;
    let mut source: Option<String> = None;
    let mut sess: Option<String> = None;
    let mut since_seq: Option<String> = None;
    let mut cursor = String::from("default");
    let mut limit: usize = 50;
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
            "--once" => {} // 默认非 follow 即 once
            "--follow" => follow = true,
            "--if-rev" => {
                i += 1;
            }
            "--timeout" => match take(&mut i) {
                Some(v) => match v.parse::<f64>() {
                    Ok(x) => timeout = x,
                    Err(_) => return Err(crate::usage(format!("--timeout 须为数值：{v}"))),
                },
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
            "--session" => match take(&mut i) {
                Some(v) => sess = Some(v),
                None => missing = true,
            },
            "--since-seq" => match take(&mut i) {
                Some(v) => since_seq = Some(v),
                None => missing = true,
            },
            "--cursor" => match take(&mut i) {
                Some(v) => cursor = v,
                None => missing = true,
            },
            "--limit" => match take(&mut i) {
                Some(v) => match v.parse::<usize>() {
                    Ok(n) => limit = n,
                    Err(_) => {
                        return Err(crate::Fail::from(format!(
                            "ValueError: --limit 须为整数：{v}"
                        )));
                    }
                },
                None => missing = true,
            },
            "--poll" => {
                take(&mut i);
            }
            s if s.starts_with("--") => return Err(crate::usage(format!("未知参数：{s}"))),
            s => return Err(crate::usage(format!("watch 不接受位置参数：{s}"))),
        }
        if missing {
            return Err(crate::usage(format!("{a} 缺少值")));
        }
        i += 1;
    }
    let filter_sess = sess.filter(|s| !s.is_empty());
    let filter_actor = actor.filter(|s| !s.is_empty());
    let filter_source = source.filter(|s| !s.is_empty());

    let base = resolve_start(since_seq.as_deref(), &cursor);
    let last_at_start = journal::last_seq();
    let backlog = if base < last_at_start {
        journal::read(
            None,
            0,
            filter_sess.as_deref(),
            Some(base),
            filter_actor.as_deref(),
            filter_source.as_deref(),
        )
        .map(|es| es.len())
        .unwrap_or(0)
    } else {
        0
    };
    if !as_json {
        let who_txt = match (&filter_actor, &filter_sess) {
            (None, None) => "全部通道".to_string(),
            (a, None) => format!("actor={}", a.as_deref().unwrap_or("")),
            (a, s) => format!(
                "actor={}{}",
                a.as_deref().unwrap_or(""),
                s.as_ref()
                    .map(|x| format!(" session={x}"))
                    .unwrap_or_default()
            ),
        };
        println!(
            "（已挂上监听：{who_txt}；超时 {:.0}s{}{}）",
            timeout,
            if follow { "，Ctrl-C 停止" } else { "" },
            if backlog > 0 {
                format!("；积压 {backlog} 条会先回放（最多 {limit} 条）")
            } else {
                String::new()
            }
        );
    }

    let t0 = Instant::now();
    let mut seen = base;
    let mut sent: usize = 0;
    let mut shown = false;
    loop {
        // 全量读 + seq>seen 过滤（read 的 session/actor/source 过滤复用）
        let batch: Vec<Value> = journal::read(
            None,
            0,
            filter_sess.as_deref(),
            None,
            filter_actor.as_deref(),
            filter_source.as_deref(),
        )
        .map(|es| {
            es.into_iter()
                .filter(|e| e.get("seq").and_then(Value::as_i64).unwrap_or(0) > seen)
                .collect()
        })
        .unwrap_or_default();
        if !batch.is_empty() {
            let mut dropped: usize = 0;
            let mut batch = batch;
            if !follow && limit > 0 && batch.len() > limit {
                dropped = batch.len() - limit;
                batch = batch.split_off(batch.len() - limit);
                if dropped > 0 {
                    println!(
                        "⚠️ 积压超过 {limit} 条：更早的 {dropped} 条未回放（完整历史用 journal --since-seq）"
                    );
                }
            }
            seen = seen.max(
                batch
                    .iter()
                    .filter_map(|e| e.get("seq").and_then(Value::as_i64))
                    .max()
                    .unwrap_or(seen),
            );
            sent += batch.len();
            if as_json {
                for e in &batch {
                    println!(
                        "{}",
                        crate::emit::ok("watch", &json!({"event": e, "cursor": seen}))
                    );
                }
            } else {
                for e in &batch {
                    println!("{}", human_line(e));
                }
            }
            shown = true;
            if !follow {
                journal::set_cursor(seen, &cursor);
                if as_json {
                    let waited = (t0.elapsed().as_millis() as f64) / 1000.0;
                    println!(
                        "{}",
                        crate::emit::ok(
                            "watch",
                            &json!({
                                "events": sent,
                                "cursor": seen,
                                "backlog": backlog,
                                "dropped_old": dropped,
                                "waited_s": (waited * 10.0).round() / 10.0,
                            }),
                        )
                    );
                }
                return Ok(());
            }
            journal::set_cursor(seen, &cursor);
        }
        if timeout > 0.0 && t0.elapsed().as_secs_f64() >= timeout {
            if as_json {
                // 手组 envelope（带 data 字段 —— emit::fail 无 data 槽）
                let env = json!({
                    "schema": 1u8,
                    "ok": false,
                    "command": "watch",
                    "error": {"code": "timeout", "message": format!("{:.0}s 内没有新操作", timeout)},
                    "data": {"cursor": seen, "backlog": backlog},
                });
                println!("{}", env);
            } else {
                eprintln!("（{:.0}s 内没有新操作，退出）", timeout);
            }
            let code = if shown { 0 } else { 2 };
            std::process::exit(code);
        }
        std::thread::sleep(Duration::from_millis(300));
    }
}
