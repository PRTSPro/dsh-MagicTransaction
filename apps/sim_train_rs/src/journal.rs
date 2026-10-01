//! 操作台账只读 —— 对齐 journal.py 的 read()（读侧；写侧 record 在批次 2 迁）。
//!
//! 等价性：Python 走「末尾 512KB 尾窗 + 截断时 full 重读」，默认 limit=50 ——
//! 窗口远大于 50 条，且截断条件触发时其结果 == 全量读取后过滤，故本实现
//! 全文件读取 + 同一套过滤，与 Python 两条路径殊途同归、逐条等价。
use serde_json::{Value, json};
use std::path::PathBuf;

use crate::session::data_dir;

pub fn path() -> PathBuf {
    data_dir().join("journal.jsonl")
}

/// str(journal.path()) —— Python pathlib 把正斜杠归一为反斜杠，这里显式对齐（互验逐字节）
pub fn path_str() -> String {
    path().to_string_lossy().replace('/', "\\")
}

fn as_set(v: Option<&str>) -> Option<Vec<String>> {
    let v = v?;
    let items: Vec<String> = v
        .split(',')
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .collect();
    if items.is_empty() { None } else { Some(items) }
}

/// 对齐 read()：时间正序、逐条过滤、末尾 limit 条（limit<=0 不截断）
#[allow(clippy::too_many_arguments)]
pub fn read(
    since: Option<&str>,
    limit: i64,
    session: Option<&str>,
    since_seq: Option<i64>,
    actor: Option<&str>,
    source: Option<&str>,
) -> Result<Vec<Value>, String> {
    let text = match std::fs::read_to_string(path()) {
        Ok(t) => t,
        Err(_) => return Ok(vec![]), // 文件缺失 → 对齐 stat OSError 返回 []
    };
    let seq_of = |e: &Value| e.get("seq").and_then(Value::as_i64).unwrap_or(0);
    let mut out: Vec<Value> = Vec::new();
    for raw in text.lines().filter(|l| !l.trim().is_empty()) {
        let Ok(e) = serde_json::from_str::<Value>(raw) else {
            continue;
        };
        if !e.is_object() {
            continue; // 对齐 _parse：非 dict 跳过
        }
        let ts = e.get("ts").and_then(Value::as_str).unwrap_or("");
        if let Some(s) = since
            && ts <= s
        {
            continue;
        }
        if let Some(sq) = since_seq
            && seq_of(&e) <= sq
        {
            continue;
        }
        if let Some(sess) = session
            && e.get("session").and_then(Value::as_str).unwrap_or("") != sess
        {
            continue;
        }
        if let Some(actors) = as_set(actor) {
            let a = e.get("actor").and_then(Value::as_str).unwrap_or("");
            if !actors.iter().any(|x| x == a) {
                continue;
            }
        }
        if let Some(sources) = as_set(source) {
            let s = e.get("source").and_then(Value::as_str).unwrap_or("");
            if !sources.iter().any(|x| x == s) {
                continue;
            }
        }
        out.push(e);
    }
    if limit > 0 && (out.len() as i64) > limit {
        let cut = out.len() as i64 - limit;
        out = out.split_off(cut as usize);
    }
    Ok(out)
}

// ---------- 写侧（批次 2）：record / next_seq / _cmdline / _summarize ----------
// 对齐 journal.record + cli._journal_cli；调用方保证 cmd 不在 _SKIP_JOURNAL 内。
// 失败一律静默（对齐 _journal_cli 的 try/except pass：记账失败不影响命令结果）。

use crate::locking::Lock;
use crate::timefmt::now_iso_seconds;

/// 记账字段（对齐 _cmdline 的固定 key 集合与顺序）
#[derive(Default, Clone)]
pub struct Fields {
    pub name: String,
    pub qty: Option<i64>,
    pub amount: Option<f64>,
    pub n: Option<i64>,
    pub code: String,
    pub freq: String,
    pub start: String,
    pub end: String,
    pub out: String,
    pub session: String,
}

static FIELDS: std::sync::Mutex<Fields> = std::sync::Mutex::new(Fields {
    name: String::new(),
    qty: None,
    amount: None,
    n: None,
    code: String::new(),
    freq: String::new(),
    start: String::new(),
    end: String::new(),
    out: String::new(),
    session: String::new(),
});

/// 各命令在参数解析完成后调用（未给出的字段保持默认 -> _cmdline 跳过）
pub fn set_fields(f: Fields) {
    if let Ok(mut g) = FIELDS.lock() {
        *g = f;
    }
}

fn push(parts: &mut Vec<String>, key: &str, v: &str, skip_empty: bool) {
    // 对齐 v not in (None, "", 0, False)：None/空串/0/False 都跳过
    if v.is_empty() && skip_empty {
        return;
    }
    parts.push(format!("{key}={v}"));
}

/// 对齐 cli._cmdline：固定 key 顺序 name qty amount n code freq start end out session
pub fn cmdline_of(cmd: &str) -> String {
    let g = FIELDS.lock().unwrap_or_else(|e| e.into_inner());
    let mut parts = vec![cmd.to_string()];
    let s = |x: &String| x.clone();
    if !g.name.is_empty() {
        push(&mut parts, "name", &s(&g.name), true);
    }
    if let Some(q) = g.qty.filter(|q| *q != 0) {
        push(&mut parts, "qty", &q.to_string(), true);
    }
    if let Some(a) = g.amount.filter(|a| *a != 0.0) {
        push(&mut parts, "amount", &fmt_f64(a), true);
    }
    if let Some(n) = g.n.filter(|n| *n != 0) {
        push(&mut parts, "n", &n.to_string(), true);
    }
    if !g.code.is_empty() {
        push(&mut parts, "code", &s(&g.code), true);
    }
    if !g.freq.is_empty() {
        push(&mut parts, "freq", &s(&g.freq), true);
    }
    if !g.start.is_empty() {
        push(&mut parts, "start", &s(&g.start), true);
    }
    if !g.end.is_empty() {
        push(&mut parts, "end", &s(&g.end), true);
    }
    if !g.out.is_empty() {
        push(&mut parts, "out", &s(&g.out), true);
    }
    if !g.session.is_empty() {
        push(&mut parts, "session", &s(&g.session), true);
    }
    parts.join(" ")
}

/// Python str(float) = 最短往返小数（与 serde_json f64 序列化一致）
fn fmt_f64(v: f64) -> String {
    serde_json::Value::from(v).to_string()
}

/// 对齐 cli._summarize（逐分支；未命中的 command（如 curve）返回 ""）
pub fn summarize_of(command: &str, data: &Value) -> String {
    if !data.is_object() {
        return String::new();
    }
    let st = data.get("status").and_then(|v| v.as_object()).cloned();
    match command {
        "status" => {
            let r = st
                .as_ref()
                .and_then(|o| o.get("return"))
                .and_then(Value::as_f64)
                .unwrap_or(0.0);
            let q = st
                .as_ref()
                .and_then(|o| o.get("qty"))
                .and_then(Value::as_i64)
                .unwrap_or(0);
            format!("收益 {:+.2}% 持仓 {q} 股", r * 100.0)
        }
        "next" => {
            let n = data
                .get("bars")
                .and_then(Value::as_array)
                .map(|a| a.len())
                .unwrap_or(0);
            let clock = st
                .as_ref()
                .and_then(|o| o.get("clock"))
                .and_then(Value::as_str);
            format!("推进 {n} 根 → 时钟 {}", clock.unwrap_or("-"))
        }
        "buy" | "sell" => {
            let tr = data.get("trade");
            let qty = tr
                .and_then(|t| t.get("qty"))
                .and_then(Value::as_i64)
                .unwrap_or(0);
            let price = fmt_json_str(
                tr.and_then(|t| t.get("price"))
                    .cloned()
                    .unwrap_or(Value::Null),
            );
            format!(
                "{} {qty} 股 @ {price}",
                if command == "buy" { "买入" } else { "卖出" }
            )
        }
        "finish" => {
            let r = data
                .get("result")
                .and_then(|r| r.get("total_return"))
                .and_then(Value::as_f64)
                .unwrap_or(0.0);
            format!("结算：收益 {:+.2}%", r * 100.0)
        }
        "replay" => {
            let a = st
                .as_ref()
                .and_then(|o| o.get("attempt"))
                .and_then(Value::as_i64)
                .unwrap_or(0);
            format!("重练 → 第 {a} 次尝试")
        }
        "new" => format!(
            "新建会话 {}",
            data.get("session").and_then(Value::as_str).unwrap_or("")
        ),
        "rm" => format!(
            "删除会话 {}",
            data.get("name").and_then(Value::as_str).unwrap_or("")
        ),
        "list" => format!(
            "会话 {} 个",
            data.get("sessions")
                .and_then(Value::as_array)
                .map(|a| a.len())
                .unwrap_or(0)
        ),
        "report" => format!(
            "报表 {} 行",
            data.get("rows")
                .and_then(Value::as_array)
                .map(|a| a.len())
                .unwrap_or(0)
        ),
        _ => String::new(),
    }
}

fn fmt_json_str(v: Value) -> String {
    match v {
        Value::String(s) => s,
        other => other.to_string(),
    }
}

/// 对齐 actor_for(source="cli")：SIM_TRAIN_ACTOR 覆盖，否则 agent
fn actor_now(source: &str) -> String {
    std::env::var("SIM_TRAIN_ACTOR").unwrap_or_else(|_| {
        if source == "cli" {
            "agent".to_string()
        } else {
            "user".to_string()
        }
    })
}

/// `data_dir()` 是否指向**契约测试夹具**（`tests/fixtures/data`）。
///
/// 2026-10-01（全项目 review 修复）：`tests/contract.rs` 用
/// `SIM_TRAIN_DATA=<manifest>/tests/fixtures/data` **就地** spawn 真实二进制，而 `curve`
/// 不在 `record_cli` 的 SKIP 名单里 → 每跑一次全测就往**主仓 track 的** `journal.jsonl`
/// 追加一条带时间戳的会话，并使 `journal_matches_python_fixture` 从此恒失败
/// （期望的 50 条 seq 10..59 变成 11..59 加一条时间戳新行），且越跑越脏。
/// 此前唯一屏障是「fixtures/data 只读」这一**机器本地、不可版本化**的 NTFS 属性
/// （git 只记 644/755，不记只读位；新克隆 / G 盘快照恢复 / checkout 重写都会丢）。
/// 现改为**代码内判据**：夹具目录一律不记账、不推进 seq —— 任何机器与 CI 都成立。
///
/// ⚠️ 判据必须**精确到 `<...>/tests/fixtures/data` 结尾**：`web_contract.rs` 的工作目录是
/// `tests/fixtures/work/web_rs_*`（真会记账，用于验 `/api/cmd` 的 seq 契约），
/// 用 `contains("tests/fixtures")` 会连它一起免记账 → web golden 契约测试失败。
fn is_test_fixture_dir(p: &std::path::Path) -> bool {
    p.to_string_lossy()
        .replace('\\', "/")
        .ends_with("/tests/fixtures/data")
}

/// 对齐 journal.record（锁内分配 seq + 追加一行）；错误上抛由调用方静默
pub fn record(
    session_name: &str,
    cmd: &str,
    ok: bool,
    summary: &str,
    rev: Option<i64>,
    source: &str,
) -> Result<i64, String> {
    if is_test_fixture_dir(&crate::session::data_dir()) {
        return Ok(0); // 契约测试夹具：只读语义，绝不落账（见 is_test_fixture_dir 注释）
    }
    let _lk = Lock::acquire("journal")?;
    let seq = next_seq()?;
    let entry = json!({
        "ts": now_iso_seconds(),
        "seq": seq,
        "rev": rev.map_or(Value::Null, |r| json!(r)),
        "session": session_name,
        "actor": actor_now(source),
        "source": source,
        "cmd": cmd,
        "ok": ok,
        "summary": summary,
    });
    use std::io::Write;
    let mut f = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(path())
        .map_err(|e| format!("journal open 失败：{e}"))?;
    writeln!(f, "{}", entry).map_err(|e| format!("journal write 失败：{e}"))?;
    Ok(seq)
}

/// 对齐 next_seq：序号文件快路径 + 台账尾部兜底（不重号），写文件失败不阻断
fn next_seq() -> Result<i64, String> {
    let p = crate::session::data_dir().join("journal.jsonl.seq");
    let mut cur = std::fs::read_to_string(&p)
        .ok()
        .and_then(|t| t.trim().parse::<i64>().ok())
        .unwrap_or(0);
    if let Some(last) = tail_last_seq() {
        cur = cur.max(last);
    }
    let n = cur + 1;
    // tmp + replace 原子写；OSError 忽略（对齐 try/except pass）
    let tmp = crate::session::data_dir().join("journal.jsonl.seq.tmp");
    if std::fs::write(&tmp, n.to_string()).is_ok() {
        let _ = std::fs::rename(&tmp, &p);
    }
    Ok(n)
}

/// 对齐 _tail_last：只读末尾 8KB，倒序找最后一条有效记录的 seq
fn tail_last_seq() -> Option<i64> {
    use std::io::{Read, Seek};
    let p = path();
    let meta = std::fs::metadata(&p).ok()?;
    let mut f = std::fs::File::open(&p).ok()?;
    let start = meta.len().saturating_sub(8192);
    f.seek(std::io::SeekFrom::Start(start)).ok()?;
    let mut buf = Vec::new();
    f.read_to_end(&mut buf).ok()?;
    let text = String::from_utf8(buf).ok()?;
    for line in text.lines().rev() {
        if line.trim().is_empty() {
            continue;
        }
        if let Ok(v) = serde_json::from_str::<Value>(line)
            && let Some(s) = v.get("seq").and_then(Value::as_i64)
        {
            return Some(s);
        }
    }
    None
}
/// 对齐 _journal_cli 的 name：args.name or current_name or ""
pub fn record_session_name() -> String {
    let g = FIELDS.lock().unwrap_or_else(|e| e.into_inner());
    if !g.name.is_empty() {
        return g.name.clone();
    }
    crate::session::current_name().unwrap_or_default()
}

/// 台账末条 seq（无台账/解析失败 = 0）
pub fn last_seq() -> i64 {
    read(None, 0, None, None, None, None)
        .ok()
        .and_then(|es| {
            es.last()
                .map(|e| e.get("seq").and_then(Value::as_i64).unwrap_or(0))
        })
        .unwrap_or(0)
}

fn cursor_path(name: &str) -> PathBuf {
    data_dir().join(format!("cursor.{name}.json"))
}

/// Agent 游标（上次看到哪儿）；解析失败 = None（= 从头回放）
pub fn get_cursor(name: &str) -> Option<i64> {
    let txt = std::fs::read_to_string(cursor_path(name)).ok()?;
    let v: Value = serde_json::from_str(&txt).ok()?;
    v.get("seq").and_then(Value::as_i64)
}

pub fn set_cursor(seq: i64, name: &str) {
    let p = cursor_path(name);
    if let Some(dir) = p.parent() {
        let _ = std::fs::create_dir_all(dir);
    }
    let tmp = p.with_extension("json.tmp");
    let body = json!({"seq": seq, "ts": crate::timefmt::now_iso_seconds()});
    if std::fs::write(&tmp, body.to_string()).is_ok() {
        let _ = std::fs::rename(&tmp, &p);
    }
}
