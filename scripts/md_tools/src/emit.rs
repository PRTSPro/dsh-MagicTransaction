//! 机器接口 envelope —— 与 apps 侧（sim_train_rs / strategy_rs / strategy.py）逐字段对齐。
//!
//! 成功：{"schema":1,"ok":true,"command":...,"data":{...}}（stdout）
//! 失败：{"schema":1,"ok":false,"command":...,"error":{code,message}}（--json 时 stdout）
//! 退出码：0 成功 / 1 业务失败(rejected/db_locked) / 2 用法错误(bad_args) / 3 内部错误。
//! md_tools 无需 sim_train 的 LAST 记账，此为精简版。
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

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::from_str;

    #[test]
    fn ok_envelope_matches_apps_schema() {
        let v: Value = from_str(&ok("build-biz", &json!({"rows": 1}))).unwrap();
        assert_eq!(v["schema"], 1);
        assert_eq!(v["ok"], true);
        assert_eq!(v["command"], "build-biz");
        assert_eq!(v["data"]["rows"], 1);
        assert!(v.get("error").is_none());
    }

    #[test]
    fn fail_envelope_matches_apps_schema() {
        let v: Value = from_str(&fail("status", "db_locked", "锁")).unwrap();
        assert_eq!(v["schema"], 1);
        assert_eq!(v["ok"], false);
        assert_eq!(v["error"]["code"], "db_locked");
        assert_eq!(v["error"]["message"], "锁");
        assert!(v.get("data").is_none());
    }
}
