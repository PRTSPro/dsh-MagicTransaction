//! 全局 `init` **幂等**的端到端判据（2026-11-11 加，配 DEF-20261110-01 的 Rust 残项修复）。
//!
//! 为什么单独一个文件：`init` 是 `OnceLock`，一个测试二进制只能验证一次「首次 init」——
//! 放在既有 `global_init.rs` 里会被同文件的首次 init 吃掉（各自独立进程才不会互相踩）。
//!
//! 钉住的契约：**同一进程只许一条 `run.start` / 一份连续 seq**（门禁 L2「seq 恰为 1..N」）。
//! 第二次 `init` 必须原样返回同一实例、不换文件、不再写 `run.start`。

use serde_json::Value;
use std::path::PathBuf;

#[test]
fn second_init_in_same_process_does_not_add_run_start() {
    let dir = std::env::temp_dir().join("adata_log_it_global_idem");
    let _ = std::fs::remove_dir_all(&dir);
    // SAFETY：本二进制只有这一个测试、此刻无其它线程读写 env（§2.4 的开关全走 env）
    unsafe {
        std::env::remove_var("ADATA_RUN_ID");
        std::env::remove_var("ADATA_CHAIN_ID");
        std::env::remove_var("ADATA_LOG_SECRETS");
        std::env::set_var("ADATA_LOG", "1");
        std::env::set_var("ADATA_LOG_CONSOLE", "0");
        std::env::set_var("ADATA_LOG_DIR", &dir);
    }

    let first = adata_log::init("itest_idem");
    let p_first = PathBuf::from(adata_log::path());
    adata_log::info("第一次 init 之后");

    // 第二次 init：必须幂等（同一实例 / 同一文件 / 不再写 run.start）
    let second = adata_log::init("第二次 init 不许换实例");
    adata_log::info("第二次 init 之后");
    assert!(
        std::ptr::eq(first, second),
        "init 必须返回同一个 Logger 实例（幂等）"
    );
    assert_eq!(
        p_first,
        PathBuf::from(adata_log::path()),
        "第二次 init 不许换落盘文件"
    );
    adata_log::finish(0);

    assert!(p_first.exists(), "未落盘: {p_first:?}");
    let raw = std::fs::read_to_string(&p_first).unwrap();
    let vs: Vec<Value> = raw
        .lines()
        .map(|l| serde_json::from_str(l).unwrap())
        .collect();
    let starts = vs
        .iter()
        .filter(|v| v["event"] == Value::from("run.start"))
        .count();
    assert_eq!(
        starts, 1,
        "同一进程只许一条 run.start（实际 {starts} 条）:\n{raw}"
    );
    assert_eq!(
        vs[0]["event"],
        Value::from("run.start"),
        "首条必须是 run.start"
    );
    for (i, v) in vs.iter().enumerate() {
        assert_eq!(
            v["seq"],
            Value::from((i + 1) as i64),
            "seq 必须 1..N 连续（门禁 L2 口径）: {v}"
        );
        assert_eq!(
            v["run_id"], vs[0]["run_id"],
            "同一进程的所有记录必须共用同一个 run_id: {v}"
        );
    }
    let last = vs.last().unwrap();
    assert_eq!(last["event"], Value::from("run.finish"));
    assert_eq!(last["rc"], Value::from(0));
    let _ = std::fs::remove_dir_all(&dir);
}
