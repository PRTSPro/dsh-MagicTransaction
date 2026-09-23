//! 批次 2 写命令状态迁移互验：seed -> 真实二进制执行 -> 归一比对 stdout + 终态文件集。
//!
//! 归一化 = 抹除时间字段（updated_at/created_at/finished_at/ts）+ canonical 序列化；
//! golden 经 serde roundtrip 统一数值格式（Python 1e-07 与 serde 1e-7 的表示差被抹平）。
//! 两用例各用独立 work 子目录，cargo test 并行安全。
use serde_json::{Value, json};
use std::path::{Path, PathBuf};
use std::process::Command;

const TIME_KEYS: [&str; 4] = ["updated_at", "created_at", "finished_at", "ts"];

fn fixtures() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures")
}

/// 递归抹时间字段（对齐 gen_write_cases.norm）
fn norm(v: &mut Value) {
    match v {
        Value::Object(map) => {
            for (k, val) in map.iter_mut() {
                if TIME_KEYS.contains(&k.as_str()) {
                    *val = Value::String(String::new());
                } else {
                    norm(val);
                }
            }
        }
        Value::Array(arr) => {
            for x in arr.iter_mut() {
                norm(x);
            }
        }
        _ => {}
    }
}

fn canon(v: Value) -> String {
    let mut v = v;
    norm(&mut v);
    v.to_string()
}

fn copy_dir(src: &Path, dst: &Path) {
    std::fs::create_dir_all(dst).expect("mkdir");
    for e in std::fs::read_dir(src).expect("read seed") {
        let e = e.expect("seed entry");
        let to = dst.join(e.file_name());
        if e.file_type().expect("ft").is_dir() {
            copy_dir(&e.path(), &to);
        } else {
            std::fs::copy(e.path(), &to).expect("copy seed file");
        }
    }
}

/// 终态文件集（对齐 gen_write_cases.build_state：sessions/current/journal/seq 四类）
fn build_state(work: &Path) -> Value {
    let mut sess = serde_json::Map::new();
    let sd = work.join("sessions");
    if let Ok(rd) = std::fs::read_dir(&sd) {
        let mut names: Vec<_> = rd
            .flatten()
            .filter(|e| e.file_name().to_string_lossy().ends_with(".json"))
            .collect();
        names.sort_by_key(|e| e.file_name());
        for e in names {
            let text = std::fs::read_to_string(e.path()).expect("read session");
            let v: Value = serde_json::from_str(&text).expect("session json");
            sess.insert(e.file_name().to_string_lossy().into_owned(), v);
        }
    }
    let current = std::fs::read_to_string(work.join("current.txt")).ok();
    let mut entries: Vec<Value> = Vec::new();
    if let Ok(text) = std::fs::read_to_string(work.join("journal.jsonl")) {
        for line in text.lines().filter(|l| !l.trim().is_empty()) {
            entries.push(serde_json::from_str::<Value>(line).expect("journal line json"));
        }
    }
    let seq = std::fs::read_to_string(work.join("journal.jsonl.seq"))
        .ok()
        .map(|s| s.trim().to_string());
    json!({"sessions": sess, "current": current, "journal": entries, "seq": seq})
}

fn run_case(case: &str, args: &[&str]) {
    let fx = fixtures();
    let seed = fx.join("seed");
    let work = fx.join("work").join(case);
    let _ = std::fs::remove_dir_all(&work);
    copy_dir(&seed, &work);

    let bin = env!("CARGO_BIN_EXE_sim_train");
    let out = Command::new(bin)
        .env("SIM_TRAIN_DATA", &work)
        .args(args)
        .output()
        .expect("spawn sim_train");
    assert!(
        out.status.success(),
        "[{case}] exit {:?} stderr: {} stdout: {}",
        out.status.code(),
        String::from_utf8_lossy(&out.stderr),
        String::from_utf8_lossy(&out.stdout)
    );

    // stdout 比对
    let got: Value = serde_json::from_slice(&out.stdout).expect("stdout json");
    let exp: Value = serde_json::from_str(
        &std::fs::read_to_string(fx.join("cases").join(case).join("stdout.golden"))
            .expect("read stdout.golden"),
    )
    .expect("stdout.golden json");
    assert_eq!(canon(got), exp.to_string(), "[{case}] stdout diff");

    // 终态文件集比对
    let got_f = canon(build_state(&work));
    let exp_f: Value = serde_json::from_str(
        &std::fs::read_to_string(fx.join("cases").join(case).join("files.golden"))
            .expect("read files.golden"),
    )
    .expect("files.golden json");
    assert_eq!(got_f, exp_f.to_string(), "[{case}] state files diff");
}

#[test]
fn rm_transitions_state() {
    run_case("rm", &["rm", "seed_rm", "-y", "--json"]);
}

#[test]
fn new_transitions_state() {
    run_case(
        "new",
        &[
            "new",
            "-c",
            "600519.SH",
            "-f",
            "day",
            "-s",
            "20240603",
            "-e",
            "20240628",
            "-k",
            "2000000",
            "--name",
            "seed_new",
            "--json",
        ],
    );
}
