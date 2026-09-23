//! 契约总闸 —— 与 Python cli.py 的 Output 类逐字段对齐（schema=1）。
//!
//! 成功：{"schema":1,"ok":true,"command":...,"data":...}（stdout）
//! 失败：{"schema":1,"ok":false,"command":...,"error":{code,message}}（as_json 走 stdout，
//!       人读走 stderr —— 对齐 Output.fail）
//! 退出码：0 成功 / 1 业务拒绝(SimError/not_found) / 2 argparse 用法 / 3 内部错误。
//! LAST 对齐 Output.last（成功出口记录，供 _journal_cli 的 summary/rev 提取）。
use serde_json::{Map, Value, json};
use std::sync::Mutex;

pub const SCHEMA: i64 = 1;

static LAST: Mutex<Option<(String, Value)>> = Mutex::new(None);

/// 成功出口：存 (command, data) 供记账（对齐 Output.emit 无条件 self.last = ...）
pub fn set_last(command: &str, data: &Value) {
    if let Ok(mut g) = LAST.lock() {
        *g = Some((command.to_string(), data.clone()));
    }
}

pub fn take_last() -> Option<(String, Value)> {
    LAST.lock().ok().and_then(|mut g| g.take())
}

pub fn ok(command: &str, data: &Value) -> String {
    set_last(command, data);
    let mut m = Map::new();
    m.insert("schema".into(), json!(SCHEMA));
    m.insert("ok".into(), json!(true));
    m.insert("command".into(), json!(command));
    m.insert("data".into(), data.clone());
    Value::Object(m).to_string()
}

pub fn fail(command: &str, code: &str, message: &str) -> String {
    let mut e = Map::new();
    e.insert("code".into(), json!(code));
    e.insert("message".into(), json!(message));
    let mut m = Map::new();
    m.insert("schema".into(), json!(SCHEMA));
    m.insert("ok".into(), json!(false));
    m.insert("command".into(), json!(command));
    m.insert("error".into(), Value::Object(e));
    Value::Object(m).to_string()
}
