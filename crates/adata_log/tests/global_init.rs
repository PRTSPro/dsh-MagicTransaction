//! 全局 init 路径的端到端（§4.2）。
//!
//! 为什么放 tests/（各自独立进程）：init 是 OnceLock **幂等**的 —— 同一个测试二进制里
//! 只能验证一次「首次 init」的行为，故每条全局用例各占一个文件；环境变量是进程级的，
//! 分开后天然不会互相踩。

use serde_json::Value;
use std::path::PathBuf;

#[test]
fn global_init_writes_run_start_and_run_finish_with_rc() {
    let dir = std::env::temp_dir().join("adata_log_it_global");
    let _ = std::fs::remove_dir_all(&dir);
    // SAFETY：本二进制只有这一个测试、此刻无其它线程读写 env（§2.4 的开关全走 env）
    unsafe {
        std::env::remove_var("ADATA_RUN_ID");
        std::env::remove_var("ADATA_CHAIN_ID");
        std::env::remove_var("ADATA_LOG_SECRETS");
        std::env::set_var("ADATA_LOG", "1");
        std::env::set_var("ADATA_LOG_LEVEL", "DEBUG");
        std::env::set_var("ADATA_LOG_CONSOLE", "0");
        std::env::set_var("ADATA_LOG_DIR", &dir);
    }
    adata_log::init("itest");
    adata_log::info("hello");
    assert_eq!(adata_log::finish(3), 3);

    let p = PathBuf::from(adata_log::path());
    assert!(p.exists(), "未落盘: {p:?}");
    assert!(p.starts_with(&dir), "落盘根必须是 ADATA_LOG_DIR: {p:?}");
    let raw = std::fs::read_to_string(&p).unwrap();
    let ls: Vec<&str> = raw.lines().collect();
    let first: Value = serde_json::from_str(ls[0]).unwrap();
    assert_eq!(first["event"], Value::from("run.start"));
    assert_eq!(first["logger"], Value::from("itest"));
    assert!(
        first["data"]["argv"].is_array(),
        "run.start 必须带 argv（§2.6）"
    );
    let last: Value = serde_json::from_str(ls[ls.len() - 1]).unwrap();
    assert_eq!(last["event"], Value::from("run.finish"));
    assert_eq!(last["rc"], Value::from(3));
    assert!(last["dur_ms"].is_i64());
    // 每条都能解析 + seq 1..N 无洞（门禁 L2 口径）
    for (i, l) in ls.iter().enumerate() {
        let v: Value = serde_json::from_str(l).unwrap();
        assert_eq!(v["seq"], Value::from((i + 1) as i64), "seq 不是 1..N: {l}");
    }
    let _ = std::fs::remove_dir_all(&dir);
}
