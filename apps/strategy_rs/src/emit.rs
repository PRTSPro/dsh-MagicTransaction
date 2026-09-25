//! 契约总闸 —— 对齐 sim_train 的 Output（schema=1），同一 envelope 风格。
//!
//! 成功：{"schema":1,"ok":true,"command":...,"data":...}（stdout）
//! 失败：{"schema":1,"ok":false,"command":...,"error":{code,message}}
//! 退出码：0 成功 / 1 业务拒绝（rejected 等 SimError 族）/ 2 用法错误 / 3 内部错误。
use serde_json::{Map, Value, json};

pub const SCHEMA: i64 = 1;

pub fn ok(command: &str, data: &Value) -> String {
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

/// 错误 → (code, exit_code)：bad_args=2 用法、rejected=1 业务、error=3 内部（对齐 sim_train）
pub fn classify(e: &str) -> (&'static str, u8) {
    if e.starts_with("bad_args:") {
        ("bad_args", 2)
    } else if e.starts_with("rejected:") || e.starts_with("no_data:") {
        ("rejected", 1)
    } else {
        ("error", 3)
    }
}
